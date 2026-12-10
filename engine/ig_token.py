"""Instagram API with Instagram Login: access-token lifecycle (same approach as TickerDaily).

- Long-lived tokens last 60 days and can be refreshed once they're >= 24 h old:
  GET graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token
- The current token lives in Supabase mtd_state (key ig_token), so a token refreshed by any run is used by every
  later run; the IG_ACCESS_TOKEN secret is only the seed. If the seed secret is replaced with a new token, the new
  one wins (see current()).
- The weekly token check (python -m engine.token_check) refreshes when 30 days or fewer remain.
Token values are never printed.
"""
import time
from typing import Optional, Tuple

import requests

from engine.config import add_secret, env
from engine.store import store

GRAPH = "https://graph.instagram.com"
LONG_LIVED = 60 * 86400
REFRESH_WITHIN_DAYS = 30
MIN_AGE = 24 * 3600
K_TOKEN, K_EXPIRES, K_REFRESHED, K_SEED = "ig_token", "ig_token_expires_at", "ig_token_refreshed_at", "ig_token_seed_fp"


class TokenError(RuntimeError):
    pass


def _fp(token: str) -> str:
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()[:16]


class InstagramToken:
    def __init__(self, session: Optional[requests.Session] = None):
        self.session = session or requests.Session()
        self.state = store()

    def current(self) -> Tuple[str, int, int]:
        seed = env("IG_ACCESS_TOKEN")
        stored = self.state.get_state(K_TOKEN)
        # a newly set IG_ACCESS_TOKEN secret replaces the stored token (e.g. after re-authorizing the app)
        if seed and (not stored or self.state.get_state(K_SEED) != _fp(seed)):
            self.state.set_state({K_TOKEN: seed, K_SEED: _fp(seed), K_EXPIRES: 0, K_REFRESHED: 0})
            stored = seed
        token = stored or seed
        if not token:
            raise TokenError("No Instagram token: set the IG_ACCESS_TOKEN secret")
        add_secret(token)
        expires = int(float(self.state.get_state(K_EXPIRES) or 0))
        refreshed = int(float(self.state.get_state(K_REFRESHED) or 0))
        return token, expires, refreshed

    @property
    def token(self) -> str:
        return self.current()[0]

    def status(self) -> dict:
        _, expires, refreshed = self.current()
        now = time.time()
        return {"days_left": round((expires - now) / 86400, 1) if expires else None,
                "last_refresh_days_ago": round((now - refreshed) / 86400, 1) if refreshed else None}

    def ensure(self, force_check: bool = False) -> dict:
        """Refresh when the expiry is unknown or 30 days or fewer remain (and the token is >= 24 h old).
        Returns {"refreshed": bool, "days_left": float|None, "error": str}."""
        token, expires, refreshed = self.current()
        now = int(time.time())
        due = not expires or (expires - now) <= REFRESH_WITHIN_DAYS * 86400 or force_check
        result = {"refreshed": False, "days_left": round((expires - now) / 86400, 1) if expires else None, "error": ""}
        if due and (not refreshed or now - refreshed >= MIN_AGE):
            ok, err = self._refresh(token)
            result["refreshed"], result["error"] = ok, err
            if ok:
                result["days_left"] = self.status()["days_left"]
        return result

    def _refresh(self, token: str) -> Tuple[bool, str]:
        try:
            r = self.session.get(f"{GRAPH}/refresh_access_token",
                                 params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
        except requests.RequestException as e:
            return False, f"refresh request failed ({type(e).__name__})"
        data = {}
        try:
            data = r.json()
        except ValueError:
            pass
        if r.status_code == 200 and data.get("access_token"):
            new = data["access_token"]
            add_secret(new)
            now = int(time.time())
            self.state.set_state({K_TOKEN: new, K_EXPIRES: now + int(data.get("expires_in") or LONG_LIVED),
                                  K_REFRESHED: now})
            return True, ""
        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        return False, f"refresh failed: HTTP {r.status_code} {str(err.get('message', ''))[:200]}".replace(token, "***")
