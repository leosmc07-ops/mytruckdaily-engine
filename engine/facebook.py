"""Facebook Page publishing, kept for later. Only used when POST_TO_FACEBOOK=true (it is false for now).

Needs FB_PAGE_ID and FB_PAGE_TOKEN (a Page access token with pages_manage_posts). Not exercised in production yet:
run a test post before switching it on.
"""
from typing import List, Optional

import requests

from engine.config import add_secret

GRAPH = "https://graph.facebook.com/v23.0"


class FacebookError(RuntimeError):
    pass


class FacebookPublisher:
    def __init__(self, page_id: str, token: str, session: Optional[requests.Session] = None):
        if not page_id or not token:
            raise FacebookError("FB_PAGE_ID / FB_PAGE_TOKEN are not set")
        add_secret(token)
        self.page_id, self.token = page_id, token
        self.session = session or requests.Session()

    def _post(self, path: str, **data) -> dict:
        data["access_token"] = self.token
        r = self.session.post(f"{GRAPH}/{path}", data=data, timeout=180)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "error" in body:
            err = body.get("error", {}) if isinstance(body, dict) else {}
            raise FacebookError(f"Facebook API error on {path}: {err.get('message', r.text[:200])} "
                                f"(code {err.get('code')})".replace(self.token, "***"))
        return body

    def publish_photos(self, image_urls: List[str], message: str) -> str:
        """Multi-photo Page post: upload each photo unpublished, then one feed post that attaches them."""
        ids = [self._post(f"{self.page_id}/photos", url=u, published="false")["id"] for u in image_urls]
        data = {"message": message}
        for i, pid in enumerate(ids):
            data[f"attached_media[{i}]"] = '{"media_fbid":"%s"}' % pid
        return self._post(f"{self.page_id}/feed", **data)["id"]

    def publish_video(self, video_url: str, message: str) -> str:
        return self._post(f"{self.page_id}/videos", file_url=video_url, description=message)["id"]
