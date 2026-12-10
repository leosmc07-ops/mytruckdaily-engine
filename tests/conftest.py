import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAKE_SECRETS = {
    "IG_ACCESS_TOKEN": "IGAAfakeTokenValue1234567890abcdefXYZ",
    "GEMINI_API_KEY": "AIzaFakeGeminiKey_1234567890abcdefgh",
    "RESEND_API_KEY": "re_fakeResendKey_1234567890abcd",
    "SUPABASE_SERVICE_KEY": "eyJhbGciOiJIUzI1NiJ9.fakepayload1234567890.fakesignature1234567890",
    "PIXABAY_API_KEY": "pixabayFakeKey1234567890",
}


class FakeResponse:
    def __init__(self, status=200, data=None, text=None, content=None):
        self.status_code = status
        self._data = data
        self.text = text if text is not None else (json.dumps(data) if data is not None else "")
        self.content = content if content is not None else self.text.encode()

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Local state in a temp folder, fake secrets in the environment, no real Supabase."""
    import engine.store as store_mod
    monkeypatch.setattr(store_mod, "DATA", tmp_path / "data")
    monkeypatch.setenv("STATE_BACKEND", "local")
    for k, v in FAKE_SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("IG_USER_ID", "17841412802395858")
    monkeypatch.setenv("ALERT_EMAIL", "alerts@example.com")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("POST_TO_FACEBOOK", raising=False)
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)      # retries / slot waits never really wait in tests
    store_mod.reset()
    yield
    store_mod.reset()
