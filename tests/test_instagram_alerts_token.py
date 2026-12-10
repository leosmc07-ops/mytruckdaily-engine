import time

import pytest

from engine import alerts
from engine.config import redact
from engine.instagram import InstagramError, InstagramPublisher
from tests.conftest import FAKE_SECRETS, FakeResponse

TOKEN = FAKE_SECRETS["IG_ACCESS_TOKEN"]


class IGSession:
    """Scripted Graph API: answers by (method, path suffix) from queues."""
    def __init__(self, script):
        self.script = script
        self.calls = []

    def request(self, method, url, params=None, data=None, timeout=None):
        path = url.split("/v23.0/")[1]
        self.calls.append((method, path, dict(params or data or {})))
        for (m, suffix), queue in self.script.items():
            if m == method and path.endswith(suffix) and queue:
                return queue.pop(0) if len(queue) > 1 else queue[0]
        raise AssertionError(f"unexpected call {method} {path}")


def err(code, sub=None, msg="error"):
    return FakeResponse(400, {"error": {"code": code, "error_subcode": sub, "message": msg}})


def test_publish_retries_while_not_ready():
    s = IGSession({("POST", "media_publish"): [err(9007, 2207027, "Media ID is not ready"), err(9007, 2207027),
                                                FakeResponse(200, {"id": "M1"})],
                   ("GET", "M1"): [FakeResponse(200, {"permalink": "https://instagram.com/p/x"})]})
    ig = InstagramPublisher(TOKEN, "17841412802395858", session=s, sleep=lambda x: None)
    res = ig.publish("C1", "carousel")
    assert res.media_id == "M1" and res.permalink.endswith("/p/x")
    assert sum(1 for c in s.calls if c[1].endswith("media_publish")) == 3


def test_publish_gives_up_after_six_tries_with_real_reason():
    s = IGSession({("POST", "media_publish"): [err(9007, 2207027, "Media ID is not ready")]})
    ig = InstagramPublisher(TOKEN, "1", session=s, sleep=lambda x: None)
    with pytest.raises(InstagramError) as e:
        ig.publish("C1", "reel")
    assert "after 6 publish attempts" in str(e.value) and "not ready" in str(e.value)


def test_expired_token_is_fatal_with_hint_and_no_token_in_message():
    s = IGSession({("POST", "/media"): [FakeResponse(400, {"error": {"code": 190, "message": f"bad token {TOKEN}"}})]})
    ig = InstagramPublisher(TOKEN, "1", session=s, sleep=lambda x: None)
    with pytest.raises(InstagramError) as e:
        ig.prepare_reel("https://x/reel.mp4", "cap")
    assert e.value.fatal and e.value.code == 190
    assert TOKEN not in e.value.report() and "IG_ACCESS_TOKEN" in e.value.hint


def test_container_error_reports_subcode():
    s = IGSession({("POST", "/media"): [FakeResponse(200, {"id": "C9"})],
                   ("GET", "C9"): [FakeResponse(200, {"status_code": "ERROR", "status": "Error: 2207026 bad format"})]})
    ig = InstagramPublisher(TOKEN, "1", session=s, sleep=lambda x: None)
    with pytest.raises(InstagramError) as e:
        ig.prepare_reel("https://x/reel.mp4", "cap")
    assert e.value.subcode == 2207026 and "H.264" in e.value.hint and not e.value.fatal


def test_carousel_flow():
    s = IGSession({("POST", "/media"): [FakeResponse(200, {"id": "K1"}), FakeResponse(200, {"id": "K2"}),
                                        FakeResponse(200, {"id": "CAR"})],
                   ("GET", "K1"): [FakeResponse(200, {"status_code": "FINISHED"})],
                   ("GET", "K2"): [FakeResponse(200, {"status_code": "FINISHED"})],
                   ("GET", "CAR"): [FakeResponse(200, {"status_code": "FINISHED"})]})
    ig = InstagramPublisher(TOKEN, "1", session=s, sleep=lambda x: None)
    assert ig.prepare_carousel(["https://x/1.jpg", "https://x/2.jpg"], "cap") == "CAR"
    car = [c for c in s.calls if c[2].get("media_type") == "CAROUSEL"][0]
    assert car[2]["children"] == "K1,K2"


def test_redact_hides_every_secret_shape():
    text = (f"token {TOKEN} key {FAKE_SECRETS['GEMINI_API_KEY']} url https://x?access_token=abc123secret&x=1 "
            f"Bearer {FAKE_SECRETS['SUPABASE_SERVICE_KEY']} re_otherResendKey1234567890 AIzaOtherKey123456789012345")
    out = redact(text)
    for v in FAKE_SECRETS.values():
        assert v not in out
    assert "abc123secret" not in out and "re_otherResendKey" not in out and "AIzaOtherKey" not in out


def test_resend_alert_sends_user_agent_and_no_secrets(capsys):
    sent = {}

    class S:
        def post(self, url, json=None, headers=None, timeout=None):
            sent.update(url=url, json=json, headers=headers)
            return FakeResponse(200, {"id": "e1"})

    assert alerts.send("Slot failed", f"reason with token {TOKEN}", session=S())
    assert sent["headers"]["User-Agent"].startswith("mytruckdaily-engine/")
    assert TOKEN not in sent["json"]["text"] and sent["json"]["to"] == ["alerts@example.com"]
    assert TOKEN not in capsys.readouterr().out


def test_slot_alert_is_sent_once():
    from engine.store import store
    calls = []
    orig = alerts.send
    alerts.send = lambda s, t, session=None: calls.append(s) or True
    try:
        alerts.slot_alert(store(), "2026-12-10T0730", "error", "x")
        alerts.slot_alert(store(), "2026-12-10T0730", "error", "x")
    finally:
        alerts.send = orig
    assert len(calls) == 1


def test_token_refresh_policy(monkeypatch):
    from engine import ig_token
    from engine.store import store
    calls = []

    class S:
        def get(self, url, params=None, timeout=None):
            calls.append(url)
            return FakeResponse(200, {"access_token": "IGAAnewRefreshedToken1234567890abcdef", "expires_in": 5184000})

    t = ig_token.InstagramToken(session=S())
    r = t.ensure()                                  # unknown expiry -> refresh
    assert r["refreshed"] and 59 <= r["days_left"] <= 60 and len(calls) == 1
    assert t.token == "IGAAnewRefreshedToken1234567890abcdef"
    assert redact("x IGAAnewRefreshedToken1234567890abcdef y") == "x *** y"
    r = t.ensure()                                  # fresh token -> no refresh
    assert not r["refreshed"] and len(calls) == 1
    st = store()
    st.set_state({"ig_token_expires_at": int(time.time()) + 20 * 86400,
                  "ig_token_refreshed_at": int(time.time()) - 40 * 86400})
    assert t.ensure()["refreshed"] and len(calls) == 2   # 20 days left -> refresh
    # a new IG_ACCESS_TOKEN secret replaces the stored token
    monkeypatch.setenv("IG_ACCESS_TOKEN", "IGAAbrandNewSeedToken1234567890abcdef")
    assert t.token == "IGAAbrandNewSeedToken1234567890abcdef"
