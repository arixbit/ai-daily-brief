# Deploy ai-daily-brief

Current pipeline (no local machine involved):

1. AIHOT publishes the daily report at 08:00 Asia/Shanghai
   (https://aihot.news/daily, open API at `/api/v1/dailies/{date}`).
2. GitHub Actions runs `scripts/import_aihot.py` at 08:03 Asia/Singapore
   (00:03 UTC). The script waits/retries if upstream is late, validates the
   report date, enriches items from `/api/v1/items`, and writes
   `public/data/daily/YYYY-MM-DD.json` plus an updated
   `public/data/manifest.json`.
3. The workflow commits only those data files
   (`Update AI brief YYYY-MM-DD`) and pushes to `main`; no change, no commit.
4. Cloudflare Pages deploys the static site from GitHub.
5. `ai.arixbit.me` points to the Cloudflare Pages project. The Xiaomu
   download page under `/xiaomu/` is part of the same `public/` deploy.

## One-time setup

The workflow file must exist at `.github/workflows/daily-brief.yml` in the
repo. It schedules `3 0 * * *` (UTC), also supports manual
`workflow_dispatch` runs with optional `date` and `dry_run` inputs, needs
`permissions: contents: write`, and uses a concurrency group so runs never
overlap. Dry-run mode generates into a temp directory and diffs against the
committed data without committing — use it to verify a change before the
first scheduled run.

Local check (pure standard-library Python 3, no key, no `.env`):

```bash
python3 scripts/import_aihot.py --dry-run
python3 -m unittest discover -s tests
```

## Cloudflare Pages

Use Cloudflare Pages with these settings:

- Framework preset: `None`
- Build command: empty
- Build output directory: `public`
- Production branch: `main`

After the first deploy, add a custom domain:

```text
ai.arixbit.me
```

Cloudflare will create or suggest the needed DNS record automatically. If you
configure DNS manually, create a `CNAME` record:

```text
ai -> <your-cloudflare-pages-project>.pages.dev
```

## Failure behaviour

- Upstream late or briefly unavailable: the importer polls for the target
  date for up to 10 minutes and backs off on 429/5xx, honouring
  `Retry-After`. Request volume is a handful per run, far below AIHOT's
  per-IP limits.
- Single items missing a summary or publish time are skipped and recorded
  in `skipped_incomplete_items` / `import_warnings`; the rest of the issue
  still publishes. A missing recommendation reason only adds a warning.
- Re-running the same date is idempotent: identical output, no commit.
- Backfilling a date older than the 7-day `/api/v1/items` window keeps the
  report items but cannot enrich them; each such item gets a
  `富化信息缺失` warning and empty enrichment fields.
- If the workflow itself fails, GitHub emails the repo owner and the run
  log shows which step failed; re-run it manually with `workflow_dispatch`
  (optionally with an explicit `date`) once upstream recovers.

## Legacy local pipeline

Before the Actions import, a Hermes task on a local Mac ran the daily job,
and before that `scripts/generate_daily.py` fetched the RSS sources in
`config/sources.json` and summarised them with a local OpenAI-compatible
model at `http://127.0.0.1:12345/v1` (`scripts/run_daily.sh` committed and
pushed the result). That code is kept for reference only; do not schedule
it. The Xiaohongshu/X publishing scripts are also local-only and depend on
login state under `~/.local/share/ai-daily-brief/`.
