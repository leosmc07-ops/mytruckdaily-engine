"""Uploads to the public Supabase Storage bucket 'mtd-media' (Instagram downloads media from a public URL).

Live posts go under posts/<slot>/, test runs under test/<run id>/ (deleted at the end of the test). Files older than
KEEP_DAYS are removed after each successful post.
"""
import mimetypes
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List

import requests

from engine.config import env, log

BUCKET = "mtd-media"
KEEP_DAYS = 14


class StorageError(RuntimeError):
    pass


class Storage:
    def __init__(self):
        self.url = env("SUPABASE_URL").rstrip("/")
        key = env("SUPABASE_SERVICE_KEY")
        if not (self.url and key):
            raise StorageError("SUPABASE_URL / SUPABASE_SERVICE_KEY are not set")
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    def public_url(self, dest: str) -> str:
        return f"{self.url}/storage/v1/object/public/{BUCKET}/{dest}"

    def upload(self, path: Path, dest: str) -> str:
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        last = ""
        for i in range(4):
            try:
                with open(path, "rb") as fh:
                    r = requests.post(f"{self.url}/storage/v1/object/{BUCKET}/{dest}", data=fh, timeout=(10, 300),
                                      headers={**self.headers, "Content-Type": ctype, "x-upsert": "true",
                                               "Cache-Control": "max-age=3600"})
                if r.status_code < 300:
                    return self.public_url(dest)
                last = f"HTTP {r.status_code} {r.text[:200]}"
                if r.status_code < 500:
                    break
            except requests.RequestException as e:
                last = type(e).__name__
            time.sleep(3 * (i + 1))
        raise StorageError(f"upload of {path.name} failed: {last}")

    def upload_all(self, paths: List[Path], prefix: str) -> List[str]:
        urls = [self.upload(p, f"{prefix}/{p.name}") for p in paths]
        self.check_public(urls[0])
        return urls

    def check_public(self, url: str) -> None:
        """Instagram fetches the URL anonymously: make sure it really is public."""
        r = requests.head(url, timeout=30, allow_redirects=True)
        if r.status_code != 200:
            raise StorageError(f"uploaded file is not publicly readable (HTTP {r.status_code}); bucket '{BUCKET}' must be public")

    def delete(self, dests: List[str]) -> None:
        if not dests:
            return
        r = requests.delete(f"{self.url}/storage/v1/object/{BUCKET}", json={"prefixes": dests},
                            headers={**self.headers, "Content-Type": "application/json"}, timeout=60)
        if r.status_code >= 300:
            log(f"   storage delete failed: HTTP {r.status_code}")

    def list(self, prefix: str) -> list:
        r = requests.post(f"{self.url}/storage/v1/object/list/{BUCKET}", timeout=60,
                          headers={**self.headers, "Content-Type": "application/json"},
                          json={"prefix": prefix, "limit": 1000, "sortBy": {"column": "name", "order": "asc"}})
        return r.json() if r.status_code < 300 else []

    def cleanup(self, keep_days: int = KEEP_DAYS) -> None:
        """Delete post folders older than keep_days (folder names start with the slot date)."""
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
            for top in ("posts", "test"):
                old = [f"{top}/{x['name']}" for x in self.list(top) if x.get("name", "") < cutoff]
                for folder in old:
                    files = [f"{folder}/{f['name']}" for f in self.list(folder) if f.get("name")]
                    self.delete(files)
                if old:
                    log(f"   storage: removed {len(old)} old {top} folder(s)")
        except Exception as e:  # noqa: BLE001
            log(f"   storage cleanup skipped: {str(e)[:120]}")
