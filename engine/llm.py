"""Gemini (Google AI Studio REST API) with model fallback.

Models are tried in order (GEMINI_MODELS overrides the list). A model that is missing, out of quota or overloaded is
skipped for the rest of the run; a model that returns unusable JSON is skipped for that request. The API key goes in
the x-goog-api-key header, never in a URL, so it can't leak into a log line.
"""
import json
import re
import time
from typing import List, Optional, Tuple

import requests

from engine.config import env, log, redact

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODELS = "gemini-2.5-flash,gemini-2.5-flash-lite,gemini-3.8-flash"


class LLMError(RuntimeError):
    pass


def models() -> List[str]:
    return [m.strip() for m in env("GEMINI_MODELS", DEFAULT_MODELS).split(",") if m.strip()]


def _extract_json(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start > 0:
        text = text[start:]
    return json.loads(text)


class Gemini:
    def __init__(self, session: Optional[requests.Session] = None):
        self.key = env("GEMINI_API_KEY")
        self.session = session or requests.Session()
        self.dead: set = set()
        self.errors: List[str] = []

    def generate(self, system: str, prompt: str, temperature: float = 0.7) -> Tuple[dict, str]:
        """JSON object from the first model that returns one. Returns (data, model)."""
        if not self.key:
            raise LLMError("GEMINI_API_KEY is not set")
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature, "responseMimeType": "application/json",
                                     "maxOutputTokens": 8192}}
        tried = []
        for model in models():
            if model in self.dead:
                continue
            tried.append(model)
            for attempt in range(2):
                try:
                    r = self.session.post(API.format(model=model), json=body, timeout=120,
                                          headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
                except requests.RequestException as e:
                    reason = f"{model}: {type(e).__name__}"
                    if attempt == 0:
                        time.sleep(5)
                        continue
                    self._fail(model, reason, dead=False)
                    break
                if r.status_code == 200:
                    try:
                        data = r.json()
                        cand = (data.get("candidates") or [{}])[0]
                        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
                        if not text:
                            raise ValueError(f"empty reply (finishReason={cand.get('finishReason')})")
                        return _extract_json(text), model
                    except ValueError as e:
                        self._fail(model, f"{model}: unusable JSON ({str(e)[:120]})", dead=False)
                        break
                reason = f"{model}: HTTP {r.status_code} {self._message(r)}"
                if r.status_code in (500, 502, 503, 504) and attempt == 0:
                    time.sleep(8)
                    continue
                # 404 model gone, 400 model not supported, 429 quota, 403 key/region, 5xx twice: skip this model
                self._fail(model, reason, dead=True)
                break
        what = "no Gemini model answered" if tried else "no Gemini model left to try"
        raise LLMError(f"{what}: " + "; ".join(self.errors[-6:]))

    def _message(self, r: requests.Response) -> str:
        try:
            return redact(r.json().get("error", {}).get("message", "")[:200])
        except ValueError:
            return redact(r.text[:200])

    def _fail(self, model: str, reason: str, dead: bool) -> None:
        reason = redact(reason)
        self.errors.append(reason)
        log(f"   model failed: {reason}" + (" (skipped for this run)" if dead else ""))
        if dead:
            self.dead.add(model)
