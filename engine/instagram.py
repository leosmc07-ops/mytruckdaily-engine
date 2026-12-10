"""Instagram publishing via the Instagram API with Instagram Login (graph.instagram.com), the same method TickerDaily
uses. No browser automation.

Carousel: one container per image (is_carousel_item) -> CAROUSEL container -> wait FINISHED -> media_publish.
Reel:     REELS container (video_url, share_to_feed) -> wait FINISHED -> media_publish.

prepare_*() builds and waits for the container; publish() is separate so the engine can render and upload early,
then publish right on the slot time. media_publish is retried every 15 s while Instagram answers "not ready"
(9007 / 2207027). Every error carries Instagram's real message, code and a hint; the token is never in a message.

Required Meta app permissions: instagram_business_basic, instagram_business_content_publish.
"""
import re
import time
from dataclasses import dataclass
from typing import List, Optional

import requests

from engine.config import add_secret, log

GRAPH = "https://graph.instagram.com/v23.0"
PUBLISH_TRIES, PUBLISH_RETRY_S = 6, 15

PERMISSION_HELP = ("The Meta app needs instagram_business_basic and instagram_business_content_publish: "
                   "developers.facebook.com > your app > Instagram > API setup with Instagram login > Generate token "
                   "for @mytruckdaily (re-authorize so the scopes are granted), then update IG_ACCESS_TOKEN.")


class InstagramError(RuntimeError):
    def __init__(self, message: str, code: Optional[int] = None, subcode: Optional[int] = None, hint: str = ""):
        super().__init__(message)
        self.code, self.subcode, self.hint = code, subcode, hint

    @property
    def fatal(self) -> bool:
        """Errors no retry or other story can fix (token, permissions, rate limit)."""
        return self.code in (190, 10, 3, 4, 17, 32, 613, 9) or (self.code is not None and 200 <= self.code <= 299) \
            or self.subcode == 2207042

    def report(self) -> str:
        parts = [str(self)]
        if self.code is not None:
            parts.append(f"(code {self.code}{'/' + str(self.subcode) if self.subcode else ''})")
        if self.hint:
            parts.append(f"-> {self.hint}")
        return " ".join(parts)


def _not_ready(e: InstagramError) -> bool:
    return e.code == 9007 or e.subcode == 2207027 or "not ready" in str(e).lower()


def hint(code: Optional[int], subcode: Optional[int], message: str) -> str:
    m = (message or "").lower()
    if code == 190:
        return ("Access token invalid or expired: generate a new long-lived token for @mytruckdaily in the Meta App "
                "Dashboard and set it with: gh secret set IG_ACCESS_TOKEN")
    if code in (10, 3) or (code is not None and 200 <= code <= 299) or "permission" in m or "not authorized" in m:
        return PERMISSION_HELP
    if code in (4, 17, 32, 613, 9) or subcode == 2207042:
        return "Rate / publishing limit reached (max 100 API-published posts per 24 h). Try again later."
    if subcode in (2207052, 2207003) or code == 9004 or ("media" in m and "url" in m):
        return ("Instagram could not download the media URL: check the Supabase bucket 'mtd-media' is public and the "
                "file URL opens in a browser.")
    if code == 9007 or subcode == 2207027:
        return "Media still processing on Instagram's side (not a format problem); retried every 15 s."
    if subcode == 2207026:
        return "Unsupported media format: images must be JPEG; Reels must be H.264/AAC MP4, 9:16, 3 s - 15 min."
    if subcode == 2207004:
        return "Image too large (max 8 MB) or wrong aspect ratio (carousel images 4:5 to 1.91:1)."
    return ""


@dataclass
class PublishResult:
    kind: str
    media_id: str
    permalink: str
    container_id: str


class InstagramPublisher:
    def __init__(self, token: str, user_id: str, session: Optional[requests.Session] = None, sleep=time.sleep):
        if not token:
            raise InstagramError("No Instagram token (IG_ACCESS_TOKEN)", hint="gh secret set IG_ACCESS_TOKEN")
        if not user_id:
            raise InstagramError("No Instagram user id (IG_USER_ID)", hint="gh secret set IG_USER_ID")
        add_secret(token)
        self.token, self.user_id = token, user_id
        self.session = session or requests.Session()
        self.sleep = sleep

    def _call(self, method: str, path: str, **params) -> dict:
        params["access_token"] = self.token
        try:
            r = self.session.request(method, f"{GRAPH}/{path}", params=params if method == "GET" else None,
                                     data=params if method != "GET" else None, timeout=120)
        except requests.RequestException as e:
            raise InstagramError(f"network error on {path.split('/')[-1]}: {type(e).__name__}")
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or "error" in data:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            msg = (err.get("error_user_msg") or err.get("message") or r.text[:300]).replace(self.token, "***")
            code, sub = err.get("code"), err.get("error_subcode")
            raise InstagramError(f"Instagram API error on {path.split('/')[-1]}: {msg}", code, sub, hint(code, sub, msg))
        return data

    # ------------------------------------------------------------------ read-only checks
    def me(self) -> dict:
        return self._call("GET", "me", fields="user_id,username,account_type")

    def publishing_limit(self) -> dict:
        data = self._call("GET", f"{self.user_id}/content_publishing_limit", fields="quota_usage,config")
        row = (data.get("data") or [{}])[0]
        return {"used": row.get("quota_usage"), "total": (row.get("config") or {}).get("quota_total")}

    # ------------------------------------------------------------------ containers
    def _wait(self, container_id: str, timeout: int) -> None:
        deadline = time.time() + timeout
        delay = 3
        while time.time() < deadline:
            data = self._call("GET", container_id, fields="status_code,status")
            status = data.get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                detail = data.get("status", "")
                m = re.search(r"(\d{7})", detail or "")
                sub = int(m.group(1)) if m else None
                raise InstagramError(f"media container {status}: {detail}", None, sub, hint(None, sub, detail))
            self.sleep(delay)
            delay = min(delay + 2, 10)
        raise InstagramError(f"media container still processing after {timeout}s")

    def prepare_carousel(self, image_urls: List[str], caption: str) -> str:
        if not 2 <= len(image_urls) <= 10:
            raise InstagramError(f"a carousel needs 2-10 images, got {len(image_urls)}")
        children = [self._call("POST", f"{self.user_id}/media", image_url=u, is_carousel_item="true")["id"]
                    for u in image_urls]
        for child in children:
            self._wait(child, timeout=180)
        container = self._call("POST", f"{self.user_id}/media", media_type="CAROUSEL", children=",".join(children),
                               caption=caption)
        self._wait(container["id"], timeout=240)
        return container["id"]

    def prepare_reel(self, video_url: str, caption: str, cover_url: Optional[str] = None) -> str:
        params = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true"}
        if cover_url:
            params["cover_url"] = cover_url
        container = self._call("POST", f"{self.user_id}/media", **params)
        self._wait(container["id"], timeout=900)
        return container["id"]

    def publish(self, container_id: str, kind: str) -> PublishResult:
        """media_publish with retries while Instagram says the media is not ready (6 tries, 15 s apart)."""
        media = None
        for attempt in range(1, PUBLISH_TRIES + 1):
            try:
                media = self._call("POST", f"{self.user_id}/media_publish", creation_id=container_id)
                break
            except InstagramError as e:
                if not _not_ready(e) or attempt == PUBLISH_TRIES:
                    if _not_ready(e):
                        e.args = (f"{e.args[0]} (after {attempt} publish attempts)",) + e.args[1:]
                    raise
                log(f"   media not ready (9007/2207027); publish retry {attempt + 1}/{PUBLISH_TRIES} in {PUBLISH_RETRY_S}s")
                self.sleep(PUBLISH_RETRY_S)
        media_id = media["id"]
        permalink = ""
        try:
            permalink = self._call("GET", media_id, fields="permalink").get("permalink", "")
        except InstagramError:
            pass
        return PublishResult(kind, media_id, permalink, container_id)
