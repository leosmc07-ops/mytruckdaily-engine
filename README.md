# My Truck Daily engine

Automated Instagram posting for **@mytruckdaily**: US trucking news for drivers, owner-operators and small fleets.
Instagram only for now (`POST_TO_FACEBOOK=false`; the Facebook code is kept for later).

## Schedule (America/New_York)

| Slot | Post | What |
|---|---|---|
| **07:30** | carousel | **Tuesday:** diesel carousel (EIA weekly retail diesel). **Other days:** alternates a **news** carousel (2 stat slides + "What this means for drivers") and a **dispatch / business tip** carousel. |
| **18:00** | reel | 30 s news reel (voiceover, kinetic captions, original music). Falls back to a news carousel. |

There are no other slots (the old 12:00 / 17:00 / 20:00 slots never existed in Supabase or GitHub and are not in the code).

## How it works

```
pg_cron (Supabase, every 5 min)  ──workflow_dispatch──►  post.yml  ──►  gate (posting_enabled? slot due? claimed?)
GitHub cron (backup, 07:40/18:10) ─────────────────────►                 │
                                                                         ▼
  claim slot (mtd_slots primary key: each slot posts once) ──► attempts, in order, until one is published:
     write (Gemini, model fallback, up to 3 drafts) ─► number check + originality check
     ─► render (approved renderers) ─► verify.py gate ─► upload (Supabase bucket mtd-media)
     ─► Instagram container ─► wait for 07:30 / 18:00 ─► publish (retried while "not ready")
  record story (never used twice) + post + rotation ──► alert by email on error / fallback
pg_cron watchdog (every 10 min): slot not claimed 30 min after start → re-trigger + alert; error / stuck → alert
token-check.yml (weekly): token valid? refresh when ≤ 30 days left; alert if not
```

**Fallback order per slot**

* Tuesday morning: diesel → news story 1 → news story 2 → tip
* News morning: news story 1 → 2 → 3 → tip
* Tip morning: tip topic → next topic → news story 1
* Evening: reel story 1 → reel story 2 → news carousel (story 1)

A fatal Instagram error (invalid token, missing permission, rate limit) stops the slot immediately.

**Content rules**

* Stories come from the RSS feeds of FreightWaves, FMCSA, Transport Topics, CCJ and Overdrive. A feed answering
  404/403/5xx is skipped and logged (FMCSA's site currently answers 403 to non-browser clients).
* Gemini writes everything in original words. A draft is rejected and rewritten (with the reasons) when:
  a figure isn't in the source article (values must match exactly: no rounding, no new years, no "1 in 4" for 23%),
  10+ consecutive words are copied from the article, or a field is missing / too long. Tips may contain no
  numbers at all.
* A story is never used twice (canonical URL + normalised title in `mtd_stories`, plus near-identical headlines
  from other outlets within 10 days). Stories that fail the checks three times are marked rejected.
* Captions end with the source line, then the media credits (Pixabay / CC0 / CC BY with full attribution).
* Photos and clips are picked automatically from Pixabay (Openverse / Wikimedia Commons as backup) and not reused
  for the last 400 media items. Exception: only ~36 Pixabay clips pass the freight-truck filter, so when a reel has
  fewer than 5 fresh clips it reuses the least recently used ones, starting later in the footage.
* The reel voiceover is one edge-tts request for the whole script, split at the sentence pauses. It is tried 3 times
  (8 s, then 15 s wait); if the service still refuses, the reel moves on to the next story.

## Layout

| Path | What |
|---|---|
| `make_news.py`, `make_tip.py`, `make_diesel.py`, `make_reel.py`, `make_music.py` | Approved renderers. Read `MTD_CONTENT`, write to `MTD_OUT` (default: `content.json` → `preview/`). |
| `verify.py` | Output checks; the publish gate. |
| `media.py` | License-checked media sources + credits. |
| `content.json` | Sample content (renders the approved previews). |
| `tips.json` | Tip topics, used in order. |
| `engine/run.py` | Orchestrator (`--scheduled`, `--catch-up`, `--test`). |
| `engine/gate.py` | Workflow gate (stdlib only). |
| `engine/slots.py` | Schedule + rotation (mirrored in SQL). |
| `engine/feeds.py`, `writer.py`, `llm.py`, `factcheck.py` | Stories, Gemini, checks. |
| `engine/render.py`, `media_pick.py` | Rendering, verify gate, JPEG conversion, media picking. |
| `engine/instagram.py`, `ig_token.py`, `facebook.py`, `storage.py` | Publishing, token lifecycle, bucket. |
| `engine/store.py`, `alerts.py` | Supabase state, Resend alerts. |
| `supabase/migrations/` | `mtd_*` tables, `mtd-media` bucket, `mtd_ops` functions, `mtd-*` cron jobs. |
| `.github/workflows/` | `post.yml`, `alert.yml`, `token-check.yml`. |
| `tests/` | Mock tests (no network). |

## Supabase (project `ticker-daily`, shared with TickerDaily)

Only `mtd_*` tables, the `mtd_ops` schema, the `mtd-media` bucket and the `mtd-dispatch` / `mtd-watchdog` /
`mtd-cleanup` cron jobs belong to this engine. Never touch TickerDaily's tables, `ticker_ops` or `ticker-*` jobs.

Tables (RLS on, no policies → service key only): `mtd_slots`, `mtd_stories`, `mtd_posts`, `mtd_publish_log`,
`mtd_state`, `mtd_alerts`, `mtd_trigger_log`.

**Master switch:** `mtd_state.posting_enabled`. While it isn't `true`, pg_cron, the watchdog, the GitHub backup cron
and `engine.run --scheduled` all do nothing.

```sql
update public.mtd_state set value = 'true',  updated_at = now() where key = 'posting_enabled';  -- go live
update public.mtd_state set value = 'false', updated_at = now() where key = 'posting_enabled';  -- stop
```

pg_cron reaches GitHub with a fine-grained token stored in Supabase Vault as **`mtd_github_dispatch_token`**
(repository `mytruckdaily-engine` only, permission Actions: read and write).

## Secrets (GitHub → Settings → Secrets and variables → Actions)

| Secret | Use |
|---|---|
| `IG_ACCESS_TOKEN` | Instagram API with Instagram Login long-lived token for @mytruckdaily (seed; refreshed copy lives in `mtd_state`) |
| `IG_USER_ID` | Instagram user id of @mytruckdaily |
| `GEMINI_API_KEY` | Google AI Studio key |
| `RESEND_API_KEY` | Alerts |
| `ALERT_EMAIL` | Where alerts go (the Resend account email) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_KEY` | State + media bucket |
| `PIXABAY_API_KEY` | Photos and clips |

Optional repository variable `GEMINI_MODELS` overrides the model order
(default `gemini-2.5-flash,gemini-2.5-flash-lite,gemini-3.8-flash`).

## Running

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # Windows; ffmpeg must be on PATH
python -m pytest -q                                                      # mock tests
python make_news.py                                                      # sample preview → preview/
python -m engine.run --test --kind all                                   # full pipeline, nothing posted
```

GitHub: **Actions → My Truck Daily post → Run workflow**: `mode=test` (nothing posted), `scheduled`, or `catch-up`
(posts today's latest missed slot, however late).

## When something fails

* Alert email (and a failed GitHub run) with every attempt's real reason.
* `mtd_publish_log` has one row per attempt (stage, reason, Instagram hint).
* Token problems: generate a new long-lived token for @mytruckdaily in the Meta App Dashboard
  (Instagram → API setup with Instagram login) and `gh secret set IG_ACCESS_TOKEN`. The new secret replaces the
  stored token automatically on the next run.
