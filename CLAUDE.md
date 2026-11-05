# Repo conventions for Claude

## GitHub Pages
- The site is served from the repo root by `.github/workflows/pages.yml`
  (Settings → Pages → Source must be "GitHub Actions").
- Keep `index.html` and `.nojekyll` at the repo root.

<!-- shared:start · written by tools/shared.mjs in cdomotor-g/atlas; the rules themselves live in its shared/ folder -->
## Shared instructions — loaded from the Atlas
The rules every one of my repositories shares live in one file in the Atlas: how to end a run (the run summary), pushing to `main`, plain words, private data, who clears what, and issue titles — <https://github.com/cdomotor-g/atlas/blob/main/shared/instructions.md>.
`.claude/settings.json` loads it when a session starts. If it is not in front of you, fetch it before you reply (`curl -fsS https://raw.githubusercontent.com/cdomotor-g/atlas/main/shared/instructions.md`) and follow it. Where this file says something different, this file wins.
<!-- shared:end -->
