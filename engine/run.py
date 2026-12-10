"""Run one schedule slot end to end.

  python -m engine.run --scheduled [--slot YYYY-MM-DDTHHMM]   claim the slot atomically, then post it
  python -m engine.run --catch-up  [--slot ...]               same, for today's latest started slot however late
  python -m engine.run --test [--kind morning|evening|news|tip|diesel|reel]
                                                              full fetch/write/render/verify + a test upload that is
                                                              deleted again; nothing is posted, claimed or recorded

A slot is a list of attempts, tried in order until one is published (whole-slot retry with fallback):
  morning, Tuesday  diesel -> news story 1 -> news story 2 -> tip
  morning, news day news story 1 -> news story 2 -> news story 3 -> tip
  morning, tip day  tip topic 1 -> tip topic 2 -> news story 1
  evening           reel story 1 -> reel story 2 -> news carousel story 1 (carousel fallback)
Each attempt: write (Gemini, number check, originality check) -> render -> verify.py gate -> upload -> Instagram.
A fatal Instagram error (bad token, missing permission, rate limit) stops the slot: retrying can't fix it.
"""
import argparse
import json
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from engine import alerts, slots
from engine.config import OUT, ROOT, env, flag, log, redact, run_id, run_url
from engine.feeds import Story, candidates
from engine.instagram import InstagramError, InstagramPublisher
from engine.llm import Gemini
from engine.media_pick import media_keys, pick_clips, pick_photos
from engine.render import RenderError, Rendered, VerifyError, render
from engine.store import Store, store
from engine.writer import WriteError, write_news, write_reel, write_tip

CTA_NEWS = "Follow for daily US trucking news, rates and regulation in 60 seconds."
CTA_TIP = "Follow for daily dispatch and business tips, rates and trucking news."
FOLLOW_LINE = "Follow My Truck Daily for more."
MAX_WAIT = timedelta(minutes=45)
RECENT_MEDIA = 400


class SkipAttempt(RuntimeError):
    """This attempt can't run (e.g. no new EIA week); move on without counting it as a failure."""


class SlotFailed(RuntimeError):
    pass


@dataclass
class Attempt:
    plan: str                         # diesel | news | tip | reel
    story: Optional[Story] = None
    topic: Optional[dict] = None
    topic_index: Optional[int] = None
    fallback: bool = False

    def label(self) -> str:
        what = self.story.title[:70] if self.story else (self.topic or {}).get("topic", "")[:70]
        return f"{self.plan}{' (fallback)' if self.fallback else ''}{': ' + what if what else ''}"


@dataclass
class Ctx:
    mode: str                         # live | test
    slot: str
    kind: str                         # morning | evening
    start: datetime
    st: Store
    plan: str = ""
    llm: Gemini = field(default_factory=Gemini)
    stories: Optional[List[Story]] = None
    avoid_media: set = field(default_factory=set)
    recent_media: List[str] = field(default_factory=list)   # media keys of past posts, oldest first
    used_media: List[str] = field(default_factory=list)     # media keys of the attempt being built
    failures: List[str] = field(default_factory=list)
    ig: Optional[InstagramPublisher] = None
    upload: bool = True

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    @property
    def live(self) -> bool:
        return self.mode == "live"


def date_label(d: datetime) -> str:
    return f"{d:%b} {d.day}, {d.year}"


# ---------------------------------------------------------------------- planning
def get_stories(ctx: Ctx) -> List[Story]:
    if ctx.stories is None:
        try:
            used = ctx.st.story_keys()
            recent = ctx.st.recent_titles(10)
        except Exception as e:  # noqa: BLE001
            raise SlotFailed(f"could not read story history from Supabase: {e}")
        log("fetching stories")
        ctx.stories = candidates(used, recent, limit=6)
    return ctx.stories


def tip_topics() -> list:
    return json.loads((ROOT / "tips.json").read_text(encoding="utf-8"))


def plan_attempts(ctx: Ctx, plan: str) -> List[Attempt]:
    """The ordered attempts for this slot (stories are fetched lazily, only when a story attempt is needed)."""
    topics = tip_topics()
    ti = int(ctx.st.get_state("tip_index", "0") or 0)

    def tips(n, fallback=False):
        return [Attempt("tip", topic=topics[(ti + i) % len(topics)], topic_index=ti + i, fallback=fallback)
                for i in range(n)]

    def stories(p, n, fallback=False, offset=0):
        return [Attempt(p, story=s, fallback=fallback) for s in get_stories(ctx)[offset:offset + n]]

    if plan == "diesel":
        return [Attempt("diesel")] + _lazy(lambda: stories("news", 2, True)) + tips(1, True)
    if plan == "news":
        return _lazy(lambda: stories("news", 3)) + tips(1, True)
    if plan == "tip":
        return tips(2) + _lazy(lambda: stories("news", 1, True))
    if plan == "reel":
        return _lazy(lambda: stories("reel", 2) + [Attempt("news", story=s, fallback=True)
                                                   for s in get_stories(ctx)[:1]])
    raise ValueError(f"unknown plan {plan}")


def _lazy(fn) -> List[Attempt]:
    try:
        return fn()
    except SlotFailed as e:
        log(f"   no story attempts: {e}")
        return []


def choose_plan(ctx: Ctx, override: str = "") -> str:
    if override in ("news", "tip", "diesel", "reel"):
        return override
    if ctx.kind == "evening":
        return "reel"
    return slots.morning_plan(ctx.start.date(), ctx.st.get_state("last_morning", "tip") or "tip")


# ---------------------------------------------------------------------- content
def _backups() -> dict:
    c = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))
    photos = [c["news"]["cover_photo"], c["news"]["cta_photo"]] + [s["photo"] for s in c["news"]["slides"]]
    photos = [{k: v for k, v in p.items() if k in ("commons", "openverse")} for p in photos]
    return {"photos": [p for p in photos if p], "clips": [cl["backup"] for cl in c["reel"]["clips"]],
            "diesel": c["diesel"]}


def _photos(ctx: Ctx, queries: List[str], n: int) -> List[dict]:
    specs = pick_photos(queries, n, ctx.avoid_media)
    bk = _backups()["photos"]
    for i, sp in enumerate(specs):
        if sp.get("pixabay"):
            sp.update(bk[i % len(bk)])            # license-safe backup if the Pixabay download fails
    ctx.avoid_media |= set(media_keys(specs))
    ctx.used_media += media_keys(specs)
    return specs


def build_content(ctx: Ctx, att: Attempt) -> tuple:
    """(renderer kind, content dict, model, meta) for an attempt."""
    ctx.used_media = []
    day = date_label(ctx.start)
    if att.plan == "news":
        n, model, _ = write_news(ctx.llm, att.story)
        ph = _photos(ctx, n.pop("photo_queries"), 5)
        n.update({"source": att.story.source, "source_title": att.story.title, "source_url": att.story.url,
                  "date": day.upper(), "cta_body": CTA_NEWS, "cta_highlight": [], "cover_style": "A",
                  "cover_photo": ph[0], "cta_photo": ph[4]})
        n["slides"][0]["photo"], n["slides"][1]["photo"] = ph[1], ph[2]
        n["take"]["photo"] = ph[3]
        return "news", {"news": n}, model, {"title": n["cover_headline"]}
    if att.plan == "reel":
        r, model, _ = write_reel(ctx.llm, att.story)
        clips = pick_clips(r.pop("clip_queries"), _backups()["clips"], ctx.avoid_media, recent=ctx.recent_media)
        ctx.avoid_media |= set(media_keys(clips))
        ctx.used_media += media_keys(clips)
        r.update({"source": att.story.source, "source_title": att.story.title, "source_url": att.story.url,
                  "voiceover": r["voiceover"] + [FOLLOW_LINE], "clips": clips, "date_label": day,
                  "source_line": f"Source: {att.story.source}", "out_name": "reel.mp4"})
        return "reel", {"reel": r}, model, {"title": r["headline"]}
    if att.plan == "tip":
        t, model, _ = write_tip(ctx.llm, att.topic)
        ph = _photos(ctx, t.pop("photo_queries"), 5)
        desk = "Dispatch desk" if att.topic["category"] == "dispatch" else "Business desk"
        t.update({"date": day.upper(), "cta_body": CTA_TIP, "footer": f"My Truck Daily · {desk}",
                  "cover_photo": ph[0], "point_photos": ph[1:4], "cta_photo": ph[4]})
        return "tip", {"tip": t}, model, {"title": t["cover_headline"]}
    if att.plan == "diesel":
        week = diesel_week()
        if ctx.live and week == ctx.st.get_state("last_diesel_week"):
            raise SkipAttempt(f"EIA has not published a new weekly diesel price yet (latest is still {week})")
        bk = _backups()["diesel"]
        try:
            ph = _photos(ctx, ["diesel fuel pump truck", "truck fuel station", "semi truck highway"], 2)
        except Exception as e:  # noqa: BLE001
            log(f"   diesel photos: using the approved defaults ({str(e)[:100]})")
            ph = [bk["cover_photo"], bk["takeaway_photo"]]
        return "diesel", {"diesel": {"cover_photo": ph[0], "takeaway_photo": ph[1], "cover_style": "A"}}, \
            "", {"title": f"Diesel, week of {week}", "week": week}
    raise ValueError(att.plan)


def diesel_week() -> str:
    """Latest EIA week (downloads EIA's public weekly workbook into cache/)."""
    sys.path.insert(0, str(ROOT))
    import make_diesel
    data = make_diesel.load_data()
    return make_diesel.stats(data)["date"]


# ---------------------------------------------------------------------- deliver
def deliver(ctx: Ctx, rendered: Rendered, att_no: int):
    """Upload, then (live) prepare the Instagram container, wait for the slot time and publish."""
    if not ctx.upload:
        log("   test mode: upload skipped (--no-upload); nothing posted")
        return None, []
    from engine.storage import Storage
    stor = Storage()
    prefix = f"posts/{ctx.slot}/a{att_no}" if ctx.live else f"test/{datetime.now(timezone.utc):%Y-%m-%d}-{run_id()}/a{att_no}"
    files = [rendered.video] if rendered.video else rendered.images
    urls = stor.upload_all(files, prefix)
    log(f"   uploaded {len(urls)} file(s) to mtd-media/{prefix}")
    if not ctx.live:
        stor.delete([f"{prefix}/{p.name}" for p in files])
        log("   test mode: upload verified and deleted; nothing posted")
        return None, urls
    if rendered.video:
        container = ctx.ig.prepare_reel(urls[0], rendered.caption)
    else:
        container = ctx.ig.prepare_carousel(urls, rendered.caption)
    wait = ctx.start - slots.now_ny()
    if wait.total_seconds() > 0:
        wait = min(wait, MAX_WAIT)
        log(f"   container ready; waiting {int(wait.total_seconds())}s to publish at {ctx.start:%H:%M} New York")
        ctx.sleep(wait.total_seconds())
    res = ctx.ig.publish(container, rendered.media_type)
    log(f"   PUBLISHED {res.kind}: {res.permalink or res.media_id}")
    if flag("POST_TO_FACEBOOK"):
        _facebook(rendered, urls)
    return res, urls


def _facebook(rendered: Rendered, urls: List[str]) -> None:
    from engine.facebook import FacebookPublisher
    try:
        fb = FacebookPublisher(env("FB_PAGE_ID"), env("FB_PAGE_TOKEN"))
        pid = fb.publish_video(urls[0], rendered.caption) if rendered.video else fb.publish_photos(urls, rendered.caption)
        log(f"   Facebook post {pid}")
    except Exception as e:  # noqa: BLE001
        log(f"   Facebook post failed (Instagram post is unaffected): {redact(e)[:300]}")


def record(ctx: Ctx, att: Attempt, kind: str, meta: dict, model: str, res, urls: List[str], content: dict) -> None:
    st = ctx.st
    if att.story:
        st.add_story({"url_key": att.story.url_key, "title_key": att.story.title_key, "title": att.story.title,
                      "url": att.story.url, "source": att.story.source, "status": "published", "slot": ctx.slot,
                      "post_kind": kind})
    st.add_post({"slot": ctx.slot, "kind": kind, "plan": att.plan, "ig_media_id": res.media_id,
                 "permalink": res.permalink, "story_url": att.story.url if att.story else None,
                 "title": meta.get("title"), "model": model, "media": urls})
    state = {}
    if ctx.kind == "morning" and att.plan in ("news", "tip"):
        state["last_morning"] = att.plan
    if att.plan == "tip":
        state["tip_index"] = att.topic_index + 1
    if att.plan == "diesel":
        state["last_diesel_week"] = meta["week"]
    # the posted media move to the end (most recent), so clips that must be reused go least-recently-used first
    used = list(dict.fromkeys(ctx.used_media))
    recent = [k for k in st.get_json("recent_media", []) if k not in used]
    state["recent_media"] = json.dumps((recent + used)[-RECENT_MEDIA:])
    st.set_state(state)


def reject_story(ctx: Ctx, att: Attempt, reason: str) -> None:
    """A story the writer couldn't get through the checks isn't tried again on later runs."""
    if ctx.live and att.story:
        try:
            ctx.st.add_story({"url_key": att.story.url_key, "title_key": att.story.title_key, "title": att.story.title,
                              "url": att.story.url, "source": att.story.source, "status": "rejected",
                              "slot": ctx.slot, "post_kind": att.plan, "reason": reason[:500]})
        except Exception as e:  # noqa: BLE001
            log(f"   could not record rejected story: {str(e)[:120]}")


# ---------------------------------------------------------------------- slot
def run_slot(ctx: Ctx, override: str = "") -> dict:
    ctx.plan = choose_plan(ctx, override)
    try:
        ctx.recent_media = list(ctx.st.get_json("recent_media", []))
    except Exception:  # noqa: BLE001
        ctx.recent_media = []
    ctx.avoid_media = set(ctx.recent_media)
    log(f"slot {ctx.slot} ({ctx.kind}) plan={ctx.plan} mode={ctx.mode}")
    attempts = plan_attempts(ctx, ctx.plan)
    if not attempts:
        raise SlotFailed("nothing to try: no usable stories and no fallback")
    for i, att in enumerate(attempts, 1):
        stage = "write"
        log(f"attempt {i}/{len(attempts)}: {att.label()}")
        base = {"slot": ctx.slot, "mode": ctx.mode, "plan": att.plan, "attempt": i,
                "story_url": att.story.url if att.story else None}
        try:
            kind, content, model, meta = build_content(ctx, att)
            stage = "render"
            out_dir = OUT / (ctx.slot if ctx.live else f"test-{ctx.slot}") / f"a{i}-{att.plan}"
            rendered = render(kind, content, out_dir)
            stage = "publish" if ctx.live else "upload"
            res, urls = deliver(ctx, rendered, i)
            ctx.st.log({**base, "stage": stage, "ok": True, "model": model,
                        "reason": res.permalink if res else "test ok"})
            if ctx.live:
                record(ctx, att, kind, meta, model, res, urls, content)
            return {"plan": att.plan, "kind": kind, "fallback": att.fallback, "attempt": i, "title": meta.get("title"),
                    "permalink": res.permalink if res else "", "media_id": res.media_id if res else "",
                    "out_dir": str(out_dir)}
        except SkipAttempt as e:
            reason, hint_, fatal = str(e), "", False
            log(f"   skipped: {reason}")
        except InstagramError as e:
            reason, hint_, fatal = e.report(), e.hint, e.fatal
        except WriteError as e:
            reason, hint_, fatal = str(e), "", False
            reject_story(ctx, att, reason)
        except (RenderError, VerifyError) as e:
            reason, hint_, fatal = str(e), "", False
        except Exception as e:  # noqa: BLE001  (storage, network, bugs): log the real reason, try the next attempt
            reason, hint_, fatal = f"{type(e).__name__}: {e}", "", False
            log(redact(traceback.format_exc())[-1500:])
        reason = redact(reason)
        ctx.failures.append(f"attempt {i} ({att.label()}) failed at {stage}: {reason}")
        short = reason if len(reason) <= 900 else reason[:250] + " [...] " + reason[-600:]   # keep the exception line
        log(f"   FAILED at {stage}: {short}")
        ctx.st.log({**base, "stage": stage, "ok": False, "reason": reason, "hint": hint_})
        if fatal:
            log("   fatal Instagram error: stopping this slot (another attempt can't fix it)")
            break
    raise SlotFailed("\n".join(ctx.failures) or "all attempts failed")


# ---------------------------------------------------------------------- entry points
def _publisher() -> InstagramPublisher:
    from engine.ig_token import InstagramToken
    tok = InstagramToken()
    info = tok.ensure()
    if info["error"]:
        log(f"   token refresh skipped/failed: {info['error']}")
    return InstagramPublisher(tok.token, env("IG_USER_ID"))


def _has_supabase(st: Store) -> bool:
    return st.remote


def live(slot_arg: str, catch_up: bool) -> int:
    st = store()
    if not _has_supabase(st):
        log("SUPABASE_URL / SUPABASE_SERVICE_KEY not set: live posting needs Supabase")
        return 1
    if not st.posting_enabled():
        log("posting_enabled is OFF in mtd_state: nothing to do")
        return 0
    now = slots.now_ny()
    slot = slot_arg or slots.due_slot(now, catch_up=catch_up)
    if not slot:
        log(f"no slot due at {now:%Y-%m-%d %H:%M} New York")
        return 0
    start, kind = slots.parse_slot(slot)
    if start - slots.LEAD[kind] > now:
        log(f"slot {slot} hasn't opened yet (dispatch from {start - slots.LEAD[kind]:%H:%M})")
        return 0
    if not catch_up and now - start > slots.LATE_LIMIT:
        log(f"slot {slot} is more than {slots.LATE_LIMIT} late: skipped")
        alerts.slot_alert(st, slot, "skipped (too late)", f"The run started at {now:%H:%M} New York, more than "
                          f"{slots.LATE_LIMIT} after the slot. Use mode=catch-up to post it anyway.")
        return 0
    if not st.claim_slot(slot, kind):
        log(f"slot {slot} already claimed by another run: nothing to do")
        return 0
    log(f"claimed slot {slot}")
    ctx = Ctx("live", slot, kind, start, st)
    try:
        ctx.ig = _publisher()
        result = run_slot(ctx)
    except Exception as e:  # noqa: BLE001
        detail = redact(e if isinstance(e, SlotFailed) else f"{type(e).__name__}: {e}")
        st.finish_slot(slot, "error", detail, ctx.plan)
        alerts.slot_alert(st, slot, "error", f"Slot {slot} ({kind}, plan {ctx.plan or '?'}) was NOT posted.\n\n{detail}")
        log(f"SLOT FAILED: {detail[:1500]}")
        return 1
    st.finish_slot(slot, "posted", result["permalink"] or result["media_id"], result["plan"])
    if result["fallback"] or ctx.failures:
        alerts.slot_alert(st, slot, "posted with fallback",
                          f"Slot {slot} was posted as {result['plan']} (attempt {result['attempt']}): "
                          f"{result['permalink']}\n\nEarlier attempts:\n" + "\n".join(ctx.failures))
    try:
        from engine.storage import Storage
        Storage().cleanup()
    except Exception as e:  # noqa: BLE001
        log(f"   storage cleanup skipped: {str(e)[:120]}")
    log(f"DONE: {result['plan']} -> {result['permalink'] or result['media_id']}")
    return 0


def test(kind_arg: str, upload: bool = True) -> int:
    """Full pipeline without posting. kind: morning | evening | news | tip | diesel | reel | all.
    'all' runs diesel, news, tip and reel one after another; it fails if any of them needed a fallback."""
    st = store()
    now = slots.now_ny()
    log("TEST MODE: nothing will be posted, claimed or recorded")
    _readonly_instagram_check()
    runs = ["diesel", "news", "tip", "reel"] if kind_arg == "all" else [kind_arg]
    shared_stories, ok = None, True
    for k in runs:
        kind = "evening" if k in ("evening", "reel") else "morning"
        slot = slots.slot_id(now.date(), "1800" if kind == "evening" else "0730")
        start, _ = slots.parse_slot(slot)
        ctx = Ctx("test", slot, kind, start, st, upload=upload, stories=shared_stories)
        log(f"===== test: {k} (slot label {slot})")
        try:
            result = run_slot(ctx, override=k if k not in ("morning", "evening") else "")
        except SlotFailed as e:
            log(f"TEST FAILED ({k}):\n{redact(e)}")
            ok = False
            continue
        finally:
            shared_stories = ctx.stories
        if shared_stories and result.get("plan") in ("news", "reel"):
            shared_stories = shared_stories[1:]          # like live: the next post uses a different story
        fb = ", via FALLBACK" if result["fallback"] else ""
        log(f"TEST PASSED ({k}): {result['plan']} rendered, verified and uploaded in {result['out_dir']} "
            f"(attempt {result['attempt']}{fb})")
        if result["fallback"] and kind_arg == "all":
            ok = False
    log("ALL TESTS PASSED" if ok else "SOME TESTS FAILED")
    return 0 if ok else 1


def _readonly_instagram_check() -> None:
    """With a token set: confirm it works and which account it is (read-only calls, nothing is posted)."""
    if not env("IG_ACCESS_TOKEN"):
        log("instagram check: IG_ACCESS_TOKEN not set (skipped)")
        return
    try:
        ig = _publisher()
        me = ig.me()
        lim = ig.publishing_limit()
        match = str(me.get("user_id")) == env("IG_USER_ID")
        log(f"instagram check: token OK for @{me.get('username')} ({me.get('account_type')}), "
            f"user id {'matches' if match else 'DOES NOT match'} IG_USER_ID, "
            f"API posts in last 24 h: {lim.get('used')}/{lim.get('total')}")
    except Exception as e:  # noqa: BLE001
        log(f"instagram check FAILED: {redact(getattr(e, 'report', lambda: str(e))())}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scheduled", action="store_true")
    g.add_argument("--catch-up", action="store_true")
    g.add_argument("--test", action="store_true")
    ap.add_argument("--slot", default="")
    ap.add_argument("--kind", default="morning", choices=["morning", "evening", "news", "tip", "diesel", "reel", "all"])
    ap.add_argument("--no-upload", action="store_true", help="test mode: skip the storage upload check")
    a = ap.parse_args(argv)
    if a.test:
        return test(a.kind, upload=not a.no_upload)
    return live(a.slot.strip(), catch_up=a.catch_up)


if __name__ == "__main__":
    sys.exit(main())
