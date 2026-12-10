"""Engine state in Supabase (ticker-daily project, mtd_* tables only), so every run sees the same history.

  mtd_slots        one row per slot: the atomic claim (primary key) + final status
  mtd_stories      every story used or rejected (never used twice)
  mtd_posts        everything published
  mtd_publish_log  every attempt, with the real failure reason
  mtd_state        key/value: Instagram token + expiry, rotation, posting_enabled switch, recent media
  mtd_alerts       one row per (slot, reason) so an alert is sent once

STATE_BACKEND=local (or no SUPABASE_URL / SUPABASE_SERVICE_KEY) keeps everything in data/*.json instead.
"""
import json
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import requests

from engine.config import ROOT, env, log, run_id

DATA = ROOT / "data"


class StoreError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self):
        self.url = env("SUPABASE_URL").rstrip("/")
        key = env("SUPABASE_SERVICE_KEY")
        self.remote = bool(self.url and key) and env("STATE_BACKEND", "supabase").lower() != "local"
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    # ------------------------------------------------------------------ rest
    def _request(self, method: str, path: str, attempts: int = 4, **kw) -> requests.Response:
        """Fresh connection per call (pooled connections go stale during a long render) + retries on 5xx/network."""
        last = None
        for i in range(attempts):
            try:
                r = requests.request(method, f"{self.url}/rest/v1/{path}", timeout=(10, 45), **kw)
                if r.status_code < 500:
                    return r
                last = StoreError(f"Supabase {method} {path}: HTTP {r.status_code} {r.text[:200]}")
            except (requests.ConnectionError, requests.Timeout) as e:
                last = StoreError(f"Supabase {method} {path}: {type(e).__name__}")
            time.sleep(2 * (i + 1))
        raise last

    def _check(self, r: requests.Response, what: str) -> requests.Response:
        if r.status_code >= 400:
            raise StoreError(f"Supabase {what}: HTTP {r.status_code} {r.text[:200]}")
        return r

    def _get(self, table: str, **params) -> list:
        return self._check(self._request("GET", table, headers=self.headers, params=params), f"read {table}").json()

    def _insert(self, table: str, row: dict, upsert: bool = False, on_conflict: str = "") -> requests.Response:
        prefer = "return=minimal" + (",resolution=merge-duplicates" if upsert else "")
        params = {"on_conflict": on_conflict} if on_conflict else None
        return self._request("POST", table, headers={**self.headers, "Prefer": prefer}, params=params, json=row)

    # ------------------------------------------------------------------ local fallback
    def _local(self, name: str):
        p = DATA / f"{name}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else ({} if name == "state" else [])

    def _save_local(self, name: str, data) -> None:
        DATA.mkdir(exist_ok=True)
        (DATA / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------------ slots
    def claim_slot(self, slot: str, kind: str, plan: str = "") -> bool:
        """Atomically claim a slot (primary key insert). False if another run already claimed it."""
        row = {"slot": slot, "kind": kind, "plan": plan, "run_id": run_id(), "claimed_at": _now()}
        if not self.remote:
            rows = self._local("slots")
            if any(r["slot"] == slot for r in rows):
                return False
            self._save_local("slots", rows + [row])
            return True
        r = self._insert("mtd_slots", row)
        if r.status_code == 409:
            return False
        self._check(r, "claim slot")
        return True

    def slot_claimed(self, slot: str) -> bool:
        if not self.remote:
            return any(r["slot"] == slot for r in self._local("slots"))
        return bool(self._get("mtd_slots", select="slot", slot=f"eq.{slot}"))

    def finish_slot(self, slot: str, status: str, detail: str = "", plan: str = "") -> None:
        patch = {"status": status, "detail": detail[:900], "finished_at": _now()}
        if plan:
            patch["plan"] = plan
        if not self.remote:
            rows = self._local("slots")
            for r in rows:
                if r["slot"] == slot:
                    r.update(patch)
            self._save_local("slots", rows)
            return
        self._check(self._request("PATCH", "mtd_slots", headers={**self.headers, "Prefer": "return=minimal"},
                                  params={"slot": f"eq.{slot}"}, json=patch), "finish slot")

    # ------------------------------------------------------------------ stories
    def story_keys(self) -> set:
        """url_key and title_key of every story ever used or rejected."""
        if not self.remote:
            rows = self._local("stories")
        else:
            rows = self._get("mtd_stories", select="url_key,title_key", limit="20000")
        return {r["url_key"] for r in rows} | {r["title_key"] for r in rows}

    def recent_titles(self, days: int = 10) -> List[str]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        if not self.remote:
            return [r["title"] for r in self._local("stories") if r.get("at", "") >= since[:19] and r.get("status") == "published"]
        return [r["title"] for r in self._get("mtd_stories", select="title", status="eq.published", at=f"gte.{since}")]

    def add_story(self, row: dict) -> None:
        row = {"at": _now(), **row}
        if not self.remote:
            self._save_local("stories", self._local("stories") + [row])
            return
        r = self._insert("mtd_stories", row, upsert=True, on_conflict="url_key")
        self._check(r, "save story")

    # ------------------------------------------------------------------ posts + log
    def add_post(self, row: dict) -> None:
        row = {"at": _now(), **row}
        if not self.remote:
            self._save_local("posts", self._local("posts") + [row])
            return
        self._check(self._insert("mtd_posts", row), "save post")

    def log(self, row: dict) -> None:
        """Publish log: never raises (a logging failure must not fail a post)."""
        row = {"at": _now(), "run_id": run_id(), "runner": "github-actions" if env("GITHUB_ACTIONS") else "local", **row}
        for k in ("reason", "hint"):
            if row.get(k):
                row[k] = str(row[k])[:1500]
        try:
            if not self.remote:
                self._save_local("publish_log", self._local("publish_log") + [row])
            else:
                self._check(self._insert("mtd_publish_log", row), "publish log")
        except Exception as e:  # noqa: BLE001
            log(f"   (publish log not saved: {str(e)[:160]})")

    # ------------------------------------------------------------------ key/value
    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        if not self.remote:
            return self._local("state").get(key, default)
        rows = self._get("mtd_state", select="value", key=f"eq.{key}")
        return rows[0]["value"] if rows else default

    def set_state(self, values: dict) -> None:
        if not self.remote:
            data = self._local("state")
            data.update({k: str(v) for k, v in values.items()})
            self._save_local("state", data)
            return
        for k, v in values.items():
            self._check(self._insert("mtd_state", {"key": k, "value": str(v), "updated_at": _now()},
                                     upsert=True, on_conflict="key"), f"save state {k}")

    def get_json(self, key: str, default):
        raw = self.get_state(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    def posting_enabled(self) -> bool:
        return (self.get_state("posting_enabled", "false") or "").lower() == "true"

    # ------------------------------------------------------------------ alerts
    def first_alert(self, slot: str, reason: str) -> bool:
        """Record (slot, reason); True only the first time, so each alert is emailed once."""
        if not self.remote:
            rows = self._local("alerts")
            if any(r["slot"] == slot and r["reason"] == reason for r in rows):
                return False
            self._save_local("alerts", rows + [{"slot": slot, "reason": reason, "at": _now()}])
            return True
        r = self._insert("mtd_alerts", {"slot": slot, "reason": reason})
        if r.status_code == 409:
            return False
        self._check(r, "save alert")
        return True


_store: Optional[Store] = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store


def reset() -> None:
    global _store
    _store = None
