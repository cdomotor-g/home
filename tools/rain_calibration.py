#!/usr/bin/env python3
"""Re-fit how much rain the water tanks collect — the dashboard's
"litres per mm of rain" and "first mm lost each day" (Days till empty card →
Forecast rain — how it's worked out).

What it does
  1. Reads the tank sensors, ThingSpeak channel and location from
     home-dashboard-config.json (repo root).
  2. Downloads every tank reading from ThingSpeak and the hourly rain for the
     house from Open-Meteo's forecast archive — the same rain series the
     dashboard's "Rain check" chart uses (the tipping-bucket gauge isn't
     trusted, so it isn't used).
  3. Works out the combined tank volume at each local midnight and the change
     over each day, then adds back a day's normal use (the median fall on dry
     days) to get what came in.
  4. Leaves out days that would mislead the fit: gaps in the data, water
     deliveries / pumping between tanks / big one-off draws, and days a tank
     was full (overflow hides how much fell).
  5. Fits litres-per-mm for several "first mm lost" values and suggests the
     pair whose total matches what the tanks really gained.

Usage (Python 3.8+, standard library only):
    python3 tools/rain_calibration.py              # whole channel history
    python3 tools/rain_calibration.py --days 120   # just the last 120 days
"""
import argparse
import datetime as dt
import json
import math
import os
import statistics
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, '..', 'home-dashboard-config.json')
UA = {'User-Agent': 'home-dashboard-rain-calibration'}


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.load(r)


def load_config():
    with open(CONFIG) as f:
        cfg = json.load(f)
    ts = cfg['settings']['thingspeak']
    loc = cfg['settings']['location']
    tanks = [s for c in cfg['collections'] for s in c['sensors']
             if s.get('kind') == 'level' and s.get('field') and s.get('diameterM')]
    if not tanks:
        sys.exit('No tank (level) sensors with a diameter in the config.')
    if loc.get('lat') is None or loc.get('lon') is None:
        sys.exit('No location in the config (Settings → Forecast location).')
    return ts, loc, tanks


def fetch_tanks(ts, tanks, start, end):
    """[(utc datetime, {sensor id: level m})] across the whole span, a month at a time."""
    rows, t = {}, start
    while t < end:
        t2 = min(end, t + dt.timedelta(days=30))
        q = {'results': 8000, 'start': t.strftime('%Y-%m-%d %H:%M:%S'),
             'end': t2.strftime('%Y-%m-%d %H:%M:%S'), 'timezone': 'Etc/UTC'}
        ch, key = ts['channelId'], ts.get('readKey')
        if key:
            q['api_key'] = key
        data = get_json(f'https://api.thingspeak.com/channels/{ch}/feeds.json?' + urllib.parse.urlencode(q))
        for r in data.get('feeds', []):
            when = dt.datetime.strptime(r['created_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)
            vals = {}
            for s in tanks:
                try:
                    v = float(r.get('field%d' % s['field']))
                except (TypeError, ValueError):
                    continue
                if v > 0.05:          # a 0 reading is a logger glitch, not an empty tank
                    vals[s['id']] = v
            if len(vals) == len(tanks):
                rows[r['entry_id']] = (when, vals)
        t = t2
    return [rows[k] for k in sorted(rows)]


def fetch_rain(loc, start, end):
    """({local date: mm}, utc offset) from Open-Meteo's forecast archive."""
    q = {'latitude': loc['lat'], 'longitude': loc['lon'], 'hourly': 'precipitation',
         'timeformat': 'unixtime', 'timezone': 'auto',
         'start_date': start.date().isoformat(), 'end_date': end.date().isoformat()}
    data = get_json('https://historical-forecast-api.open-meteo.com/v1/forecast?' + urllib.parse.urlencode(q))
    off = dt.timedelta(seconds=data.get('utc_offset_seconds', 0))
    days = {}
    for t, mm in zip(data['hourly']['time'], data['hourly']['precipitation']):
        if mm is None:
            continue
        # each value is the rain in the hour ending at t
        local = dt.datetime.fromtimestamp(t - 1, dt.timezone.utc) + off
        days[local.date()] = days.get(local.date(), 0.0) + mm
    return days, off


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--days', type=int, default=None, help='only the last N days (default: all history)')
    args = ap.parse_args()

    ts, loc, tanks = load_config()
    area = {s['id']: math.pi / 4 * s['diameterM'] ** 2 * 1000 for s in tanks}   # litres per metre of level
    end = dt.datetime.now(dt.timezone.utc)
    if args.days:
        start = end - dt.timedelta(days=args.days)
    else:
        info = get_json(f"https://api.thingspeak.com/channels/{ts['channelId']}/feeds.json?results=1"
                        + (f"&api_key={ts['readKey']}" if ts.get('readKey') else ''))
        start = dt.datetime.strptime(info['channel']['created_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)

    print(f'Downloading tank readings {start.date()} → {end.date()} …')
    readings = fetch_tanks(ts, tanks, start, end)
    print(f'  {len(readings)} readings')
    rain, off = fetch_rain(loc, start, end)
    print(f'  {len(rain)} days of rain from Open-Meteo')
    if len(readings) < 200:
        sys.exit('Not enough tank readings to fit.')

    # each tank's level at each local midnight: median of readings within ±2 h
    top = {s['id']: max(v[s['id']] for _, v in readings) for s in tanks}   # highest level reached = full
    def midnight_levels(day):
        mid = dt.datetime.combine(day, dt.time(0), tzinfo=dt.timezone.utc) - off
        near = [v for t, v in readings if abs((t - mid).total_seconds()) <= 7200]
        if len(near) < 3:
            return None
        return {k: statistics.median(v[k] for v in near) for k in area}

    first = (readings[0][0] + off).date() + dt.timedelta(days=1)
    last = (readings[-1][0] + off).date()
    days, d = [], first
    while d < last:
        a, b = midnight_levels(d), midnight_levels(d + dt.timedelta(days=1))
        if a and b and d in rain:
            change = {k: (b[k] - a[k]) * area[k] for k in area}
            days.append({'day': d, 'rain': rain[d], 'prev': rain.get(d - dt.timedelta(days=1), 0.0),
                         'dV': sum(change.values()), 'change': change,
                         'full': any(max(a[k], b[k]) > top[k] - 0.05 for k in area)})
        d += dt.timedelta(days=1)

    dry = [-x['dV'] for x in days if x['rain'] < 0.3 and x['prev'] < 0.3 and abs(x['dV']) < 1500]
    if len(dry) < 5:
        sys.exit('Too few dry days to work out normal use.')
    use = statistics.median(dry)

    def manual(x):
        gained = x['dV'] + use
        ch = list(x['change'].values())
        transfer = len(ch) > 1 and max(ch) > 800 and min(ch) < -800      # pumped from one tank to another
        delivery = x['rain'] < 2 and abs(gained) > 1500                  # truck, refill, or a big one-off draw
        return transfer or delivery
    good = [x for x in days if not x['full'] and not manual(x)]
    print(f'\nNormal use (median fall on {len(dry)} dry days): {use:,.0f} L/day')
    print(f'Days used for the fit: {len(good)} of {len(days)} '
          f'(left out: {sum(x["full"] for x in days)} with a full tank, '
          f'{sum(manual(x) and not x["full"] for x in days)} deliveries / transfers / big draws)')

    gained = [x['dV'] + use for x in good]
    obs_total = sum(gained)
    print(f'\n first mm lost | litres per mm | predicted total vs measured {obs_total:,.0f} L | typical miss per day')
    best = None
    for loss in [0, 0.5, 1, 1.5, 2, 2.5, 3]:
        xs = [max(0.0, x['rain'] - loss) for x in good]
        sxx = sum(v * v for v in xs)
        if sxx == 0:
            continue
        k = sum(v * g for v, g in zip(xs, gained)) / sxx
        pred = sum(k * v for v in xs)
        rmse = math.sqrt(sum((k * v - g) ** 2 for v, g in zip(xs, gained)) / len(good))
        print(f'   {loss:>4.1f} mm    |   {k:>6.0f} L    |   {pred:>10,.0f} L                    |   {rmse:,.0f} L')
        if best is None or abs(pred - obs_total) < abs(best[2] - obs_total):
            best = (loss, k, pred)
    if best:
        print(f'\nSuggested: {best[1]:.0f} L per mm after the first {best[0]:g} mm each day '
              f'(the pair whose total matches what the tanks gained).')
        print('Enter it on the dashboard: Days till empty → Forecast rain — how it’s worked out.')
    print('\nThe biggest misses are usually summer storms that hit nearby but not the house; '
          'more wet-season data will steady the fit.')


if __name__ == '__main__':
    main()
