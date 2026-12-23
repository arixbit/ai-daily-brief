# ai-daily-brief

Minimal Chinese AI daily brief for `ai.arixbit.me`.

The daily brief is imported from the AIHOT open API
(https://aihot.news/daily, published 08:00 Asia/Shanghai) by
`scripts/import_aihot.py`, written as static JSON under `public/data/`, and
served by a lightweight reading-first website on Cloudflare Pages. A GitHub
Actions schedule runs the import every day at 08:03 Asia/Singapore and
commits the data; the push deploys the site. No local machine is involved.

## Commands

Import today's brief (or a specific date), dry-run first if unsure:

```bash
python3 scripts/import_aihot.py --dry-run
python3 scripts/import_aihot.py --date 2026-12-23 --dry-run
python3 scripts/import_aihot.py
```

Pure standard-library Python 3; no `.env`, no API key, no local model.
The importer validates the report date, enriches items from
`/api/v1/items` (original title, recommendation reason, publish time),
deduplicates, records warnings for missing fields instead of failing the
whole issue, and merges the day into `public/data/manifest.json`
idempotently.

Tests (offline fixtures):

```bash
python3 -m unittest discover -s tests
```

### Legacy generator

`scripts/generate_daily.py` + `config/sources.json` + `scripts/run_daily.sh`
are the old pipeline (RSS sources + a local OpenAI-compatible model at
`http://127.0.0.1:12345/v1`, driven by a Hermes task on a local Mac). It is
kept for reference and is **not** part of the daily flow anymore.

Xiaohongshu/X publishing below is separate from the daily import and still
depends on local login state under `~/.local/share/ai-daily-brief/`; it is not run by the
scheduled workflow.

Xiaohongshu assets and publishing:

```bash
npm install
scripts/run_xhs_publish.sh --date 2026-05-26 --no-publish
scripts/run_xhs_publish.sh --date 2026-05-26 --login-wait 300
```

The XHS flow renders 15 Kami-style PNG cards, fills title/body/settings, and
publishes directly. It uses a dedicated Chrome profile at
`~/.local/share/ai-daily-brief/xhs-chrome-profile`; run once with `--login-wait 300` to log in.

X assets and publishing:

```bash
scripts/run_x_publish.sh --date 2026-05-26 --no-publish
node scripts/x_api_auth.mjs
scripts/run_x_publish.sh --date 2026-05-26 --dry-run
scripts/run_x_publish.sh --date 2026-05-26
```

The X flow renders 4 Kami-style PNG cards for the first 12 news items and
publishes one post with 4 images through the X API. Configure `X_CLIENT_ID`
in `.env`, run `node scripts/x_api_auth.mjs` once, and the refresh token is
stored at `~/.local/share/ai-daily-brief/x-api-token.json`.

If the API is unavailable, the old browser fallback can still be used with:

```bash
scripts/run_x_publish.sh --date 2026-05-26 --browser --dry-run
```

## Configuration

- Upstream: AIHOT open API (`/api/v1/dailies/{date}` + `/api/v1/items`),
  anonymous and read-only; attribution and original links are kept per item.
- Site files: `public/` (the Xiaomu download page lives in `public/xiaomu/`)
- Daily JSON: `public/data/daily/YYYY-MM-DD.json`
- Manifest: `public/data/manifest.json`
- Legacy news sources: `config/sources.json` (old generator only)
- XHS generated assets: `xhs-drafts/YYYY-MM-DD-kami-news/`
- X generated assets: `x-drafts/YYYY-MM-DD-kami-x/`

Deployment details are in `docs/deploy.md`.
