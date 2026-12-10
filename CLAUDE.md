# CLAUDE.md: My Truck Daily engine

Read README.md first: it describes the schedule, the pipeline and where everything lives.

## Hard rules

- **Never print keys or tokens.** Not in commands, logs, commits, alerts or chat. Check secrets by name only
  (`gh secret list`). All engine output goes through `engine.config.redact()`; keep it that way for new code.
- **Instagram only.** `POST_TO_FACEBOOK` stays `false` unless the owner says otherwise. Keep the Facebook code.
- **posting_enabled is the owner's switch.** Never set `mtd_state.posting_enabled` to `true` without the owner
  explicitly saying go. Test with `mode=test` (nothing posted).
- **Shared Supabase project (`ticker-daily`).** Touch only `mtd_*` tables, the `mtd_ops` schema, the `mtd-media`
  bucket and `mtd-*` cron jobs. Never modify TickerDaily's tables, `ticker_ops` or `ticker-*` jobs.
- **Schedule is exactly two slots:** 07:30 carousel, 18:00 reel (America/New_York). If it changes, update
  `engine/slots.py`, the SQL in a new migration (`mtd_ops.due_slot`, `mtd_ops.watch_slot`), the backup cron in
  `post.yml`, the tests and README together.
- **Approved renderers:** don't change the look of `make_*.py` output without the owner's approval.
  `python make_news.py` with the default `content.json` must still produce the approved preview pixel for pixel.
  Reels use the portrait crop (`FIT = "crop"` in make_reel.py, owner's choice 2026-12-10); `"fit": "blur"` in the
  reel content gives the blurred-background fit.
- **Number check is strict on purpose:** every figure must be in the source article; tips have no figures.
  Don't loosen it to get a post through.
- Commit everything (code, migrations, docs) and push to `leosmc07-ops/mytruckdaily-engine` so nothing is lost.

## Working on it

- Tests: `.venv/Scripts/python -m pytest -q` (no network; secrets are fakes). Add a test for every behavior change.
- Full dry run: `python -m engine.run --test --kind all` (needs the env vars from README; uploads a test file
  to the bucket and deletes it; never posts).
- Supabase changes: add a new file in `supabase/migrations/` and apply it; don't edit applied migrations.
- Renderers run as subprocesses with `MTD_CONTENT` / `MTD_OUT`; `verify.py` checks exactly that output folder.
- Windows dev box: files are CRLF in the working tree (`core.autocrlf=true`); Python 3.14 locally, 3.12 on Actions.
