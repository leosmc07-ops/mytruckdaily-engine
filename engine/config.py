"""Settings, secret redaction and logging. Secret values are never printed: every log line goes through redact()."""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out"
UA = "mytruckdaily-engine/1.0 (+https://github.com/leosmc07-ops/mytruckdaily-engine)"

SECRET_ENV = ("IG_ACCESS_TOKEN", "GEMINI_API_KEY", "RESEND_API_KEY", "SUPABASE_SERVICE_KEY", "PIXABAY_API_KEY",
              "FB_PAGE_TOKEN", "IG_APP_SECRET")
_extra_secrets: set = set()

# query-string / header shapes that can carry a credential even when we don't know its value
_PATTERNS = [
    (re.compile(r"(access_token|api_key|apikey|key|client_secret|token)=([^&\s\"']+)", re.I), r"\1=***"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I), r"\1***"),
    (re.compile(r"\b(IGAA|EAA)[A-Za-z0-9]{20,}"), "***"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "***"),
    (re.compile(r"\bre_[A-Za-z0-9_]{16,}"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "***"),
]


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def flag(name: str, default: bool = False) -> bool:
    v = env(name)
    return default if not v else v.lower() in ("1", "true", "yes", "on")


def add_secret(value: str) -> None:
    """Register a secret that isn't in the environment (e.g. a refreshed token) so redact() hides it."""
    if value and len(value) >= 8:
        _extra_secrets.add(value)


def redact(text) -> str:
    text = str(text)
    for name in SECRET_ENV:
        v = os.environ.get(name, "")
        if v and len(v) >= 8:
            text = text.replace(v, "***")
    for v in _extra_secrets:
        text = text.replace(v, "***")
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    return text


def log(*parts) -> None:
    print(redact(" ".join(str(p) for p in parts)), flush=True)
    sys.stdout.flush()


def run_id() -> str:
    return env("GITHUB_RUN_ID", "local")


def run_url() -> str:
    rid = env("GITHUB_RUN_ID")
    return f"https://github.com/leosmc07-ops/mytruckdaily-engine/actions/runs/{rid}" if rid else "(local run)"
