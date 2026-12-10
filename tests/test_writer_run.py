from datetime import datetime, timedelta, timezone

import json

import pytest

from engine import run, slots, writer
from engine.feeds import Story
from engine.instagram import InstagramError, PublishResult
from engine.render import RenderError, Rendered
from engine.store import store
from tests.conftest import FAKE_SECRETS

SRC_TEXT = ("Spot rates for dry van loads rose 12% this week to $2.45 a mile while contract rates held at $2.31, "
            "according to the latest data. Carriers rejected 7.5% of tendered loads. " * 5)


def story(i=1):
    return Story("FreightWaves", f"Spot rates climb as capacity tightens, part {chr(64 + i)}", f"https://fw.com/s{i}",
                 datetime.now(timezone.utc) - timedelta(hours=1), SRC_TEXT)


def news_draft(stat1="12%", body_extra=""):
    return {"kicker": "RATES", "cover_headline": "Spot rates are climbing again", "cover_sub": "Capacity is tighter.",
            "highlight": "climbing",
            "slides": [{"kicker": "THE NUMBERS", "stat": stat1, "stat_label": "Dry van spot rate change",
                        "body": "Spot rates moved up this week." + body_extra},
                       {"kicker": "THE CATCH", "stat": "$2.31", "stat_label": "Contract rate per mile",
                        "body": "Contract pay held steady."}],
            "take": {"points": [{"title": "Check the spot board", "body": "Loads pay more now."},
                                {"title": "Hold your rate", "body": "Don't take the first offer."},
                                {"title": "Watch tender rejects", "body": "They show where capacity is tight."}]},
            "cta_title": "Know your numbers.", "caption_title": "Spot rates climb",
            "caption_body": "Spot rates rose this week.\n\nWhat this means for drivers: negotiate harder.",
            "hashtags": "#trucking #freight #spotrates #truckers #owneroperator #dryvan",
            "photo_queries": ["semi truck highway"]}


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def generate(self, system, prompt, temperature=0.7):
        self.prompts.append(prompt)
        return self.replies.pop(0), "gemini-test"


def test_writer_rejects_unsourced_figure_then_accepts_fix():
    llm = FakeLLM([news_draft(stat1="1 in 4"), news_draft()])
    content, model, tries = writer.write_news(llm, story())
    assert tries == 2 and content["slides"][0]["stat"] == "12%"
    assert "not in the article: 1, 4" in llm.prompts[1]


def test_writer_gives_up_after_three_drafts():
    llm = FakeLLM([news_draft(stat1="99%")] * 3)
    with pytest.raises(writer.WriteError) as e:
        writer.write_news(llm, story())
    assert "99" in str(e.value) and len(llm.prompts) == 3


def test_writer_rejects_copied_phrase():
    copied = news_draft(body_extra=" Dry van loads rose 12% this week to $2.45 a mile while contract rates held.")
    llm = FakeLLM([copied, news_draft()])
    _, _, tries = writer.write_news(llm, story())
    assert tries == 2 and "copied from the article" in llm.prompts[1]


def test_tip_with_any_number_is_rejected():
    tip = {"kicker": "x", "cover_headline": "Read every rate con", "cover_sub": "It protects your pay.",
           "highlight": "rate", "points": [{"title": "Check the rate", "body": "Match it to the call."},
                                           {"title": "Check detention", "body": "Get it in writing."},
                                           {"title": "Check the dates", "body": "Make sure pickup fits your clock."}],
           "cta_title": "Read before you roll.", "caption_title": "Rate cons",
           "caption_body": "Read every rate confirmation before you sign it, every time.",
           "hashtags": "#trucking #dispatch #owneroperator #truckers #freight #ratecon", "photo_queries": []}
    bad = {**tip, "cover_sub": "It takes 5 minutes."}
    llm = FakeLLM([bad, tip])
    content, _, tries = writer.write_tip(llm, {"category": "dispatch", "topic": "rate cons"})
    assert tries == 2 and content["kicker"] == "DISPATCH TIP"
    assert "tips must contain no numbers" in llm.prompts[1]


# ---------------------------------------------------------------------- slot runs with fakes
class FakeIG:
    def __init__(self, fail=None):
        self.fail = fail or []
        self.published = []

    def prepare_reel(self, url, caption):
        return self._maybe("REEL")

    def prepare_carousel(self, urls, caption):
        return self._maybe("CAR")

    def _maybe(self, cid):
        if self.fail:
            raise self.fail.pop(0)
        return cid

    def publish(self, cid, kind):
        self.published.append(kind)
        return PublishResult(kind, f"M-{cid}", f"https://instagram.com/p/{cid}", cid)


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    """Stub content, render and upload; record what happens."""
    log = {"built": [], "rendered": []}
    monkeypatch.setattr(run, "OUT", tmp_path / "out")
    monkeypatch.setattr(run, "get_stories", lambda ctx: [story(1), story(2), story(3)])

    def build(ctx, att):
        log["built"].append(att.plan)
        kind = "reel" if att.plan == "reel" else att.plan
        return kind, {kind: {}}, "gemini-test", {"title": att.label(), "week": "2026-12-07"}

    def render(kind, content, out_dir):
        log["rendered"].append(kind)
        if log.get("render_fail") and log["render_fail"][0] == kind:
            log["render_fail"].pop(0)
            raise RenderError(f"{kind} render failed: ffmpeg exploded")
        out_dir.mkdir(parents=True, exist_ok=True)
        return Rendered(kind, out_dir, video=out_dir / "reel.mp4" if kind == "reel" else None,
                        images=[] if kind == "reel" else [out_dir / "1.jpg", out_dir / "2.jpg"], caption="cap")

    class Stor:
        def upload_all(self, files, prefix):
            return [f"https://cdn/{prefix}/{f.name}" for f in files]

        def delete(self, d):
            pass

        def cleanup(self):
            pass

    import engine.storage
    monkeypatch.setattr(run, "build_content", build)
    monkeypatch.setattr(run, "render", render)
    monkeypatch.setattr(engine.storage, "Storage", Stor)
    return log


def ctx_for(slot, ig):
    start, kind = slots.parse_slot(slot)
    c = run.Ctx("live", slot, kind, start, store())
    c.ig = ig
    c.sleep = lambda s: None
    return c


def test_evening_reel_falls_back_to_carousel(fakes):
    fakes["render_fail"] = ["reel", "reel"]
    ig = FakeIG()
    res = run.run_slot(ctx_for("2026-12-10T1800", ig))
    assert fakes["built"] == ["reel", "reel", "news"]
    assert res["plan"] == "news" and res["fallback"] and ig.published == ["carousel"]
    st = store()
    assert st.get_state("last_morning") is None          # the evening slot never touches the morning rotation
    assert len(st._local("stories")) == 1 and st._local("stories")[0]["status"] == "published"


def test_morning_news_retries_next_story_then_records(fakes):
    fakes["render_fail"] = ["news"]
    ig = FakeIG()
    st = store()
    st.set_state({"last_morning": "tip"})
    res = run.run_slot(ctx_for("2026-12-10T0730", ig))     # Thursday, last was tip -> news
    assert res["plan"] == "news" and res["attempt"] == 2
    assert st.get_state("last_morning") == "news"
    logs = st._local("publish_log")
    assert [l["ok"] for l in logs] == [False, True] and "ffmpeg exploded" in logs[0]["reason"]


def test_tuesday_is_diesel(fakes):
    ig = FakeIG()
    res = run.run_slot(ctx_for("2026-12-08T0730", ig))
    assert res["plan"] == "diesel" and store().get_state("last_diesel_week") == "2026-12-07"


def test_tip_day_advances_topic(fakes):
    st = store()
    st.set_state({"last_morning": "news", "tip_index": "4"})
    res = run.run_slot(ctx_for("2026-12-10T0730", FakeIG()))
    assert res["plan"] == "tip" and st.get_state("tip_index") == "5" and st.get_state("last_morning") == "tip"


def test_fatal_instagram_error_stops_the_slot(fakes):
    ig = FakeIG(fail=[InstagramError("Instagram API error on media: Invalid OAuth access token", 190, None, "new token")])
    with pytest.raises(run.SlotFailed) as e:
        run.run_slot(ctx_for("2026-12-10T1800", ig))
    assert fakes["built"] == ["reel"] and "code 190" in str(e.value)


def test_non_fatal_instagram_error_tries_next_attempt(fakes):
    ig = FakeIG(fail=[InstagramError("media container ERROR: 2207026", None, 2207026, "format")])
    res = run.run_slot(ctx_for("2026-12-10T1800", ig))
    assert res["plan"] == "reel" and res["attempt"] == 2


def test_live_claims_once_and_respects_posting_switch(fakes, monkeypatch, capsys):
    st = store()
    monkeypatch.setattr(run, "_has_supabase", lambda s: True)          # local store stands in for Supabase
    monkeypatch.setattr(run, "_publisher", lambda: FakeIG())
    monkeypatch.setattr(slots, "now_ny", lambda: datetime(2026, 12, 10, 17, 40, tzinfo=slots.NY))
    assert run.live("", False) == 0 and fakes["built"] == []           # posting_enabled defaults to OFF
    st.set_state({"posting_enabled": "true"})
    assert run.live("", False) == 0 and fakes["built"] == ["reel"]
    assert run.live("", False) == 0 and fakes["built"] == ["reel"]     # second trigger: already claimed
    assert st._local("slots")[0]["status"] == "posted"
    out = capsys.readouterr().out
    assert "posting_enabled is OFF" in out and "already claimed" in out
    for v in FAKE_SECRETS.values():
        assert v not in out


def test_failed_slot_alerts_once_and_marks_error(fakes, monkeypatch):
    st = store()
    fakes["render_fail"] = ["reel", "reel", "news"]
    sent = []
    import engine.alerts as al
    monkeypatch.setattr(al, "send", lambda s, t, session=None: sent.append((s, t)) or True)
    monkeypatch.setattr(run, "_publisher", lambda: FakeIG())
    monkeypatch.setattr(slots, "now_ny", lambda: datetime(2026, 12, 11, 17, 45, tzinfo=slots.NY))
    monkeypatch.setattr(st, "remote", True)
    monkeypatch.setattr(st, "posting_enabled", lambda: True)
    monkeypatch.setattr(st, "claim_slot", lambda *a, **k: True)
    calls = {}
    monkeypatch.setattr(st, "finish_slot", lambda slot, status, detail="", plan="": calls.update(status=status, detail=detail))
    monkeypatch.setattr(st, "first_alert", lambda slot, reason: True)
    monkeypatch.setattr(st, "story_keys", lambda: set())
    monkeypatch.setattr(st, "recent_titles", lambda days=10: [])
    monkeypatch.setattr(st, "get_state", lambda k, d=None: d)
    monkeypatch.setattr(st, "get_json", lambda k, d: d)
    monkeypatch.setattr(st, "log", lambda row: None)
    assert run.live("", False) == 1
    assert calls["status"] == "error" and "ffmpeg exploded" in calls["detail"]
    assert len(sent) == 1 and "NOT posted" in sent[0][1]


def test_posted_media_move_to_the_end_of_recent(fakes, monkeypatch):
    built = run.build_content

    def build(ctx, att):
        ctx.used_media = ["pixabay:2", "pixabay:9"]          # 2 is a reused clip, 9 is new
        return built(ctx, att)

    monkeypatch.setattr(run, "build_content", build)
    st = store()
    st.set_state({"recent_media": json.dumps(["pixabay:1", "pixabay:2", "pixabay:3"])})
    run.run_slot(ctx_for("2026-12-10T1800", FakeIG()))
    assert st.get_json("recent_media", []) == ["pixabay:1", "pixabay:3", "pixabay:2", "pixabay:9"]
