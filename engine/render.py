"""Run the approved renderers on generated content, then the verify.py gate, then prepare files for Instagram.

Each renderer runs in its own process with MTD_CONTENT / MTD_OUT pointing at this post's folder, so its module-level
content is fresh and its output folder holds only this post. verify.py then checks exactly that folder (sizes, blank
slides, reel duration/resolution/audio/black frames, caption credits). Nothing is published unless it passes.
"""
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from engine.config import ROOT, log, redact

SCRIPTS = {"news": "make_news.py", "tip": "make_tip.py", "diesel": "make_diesel.py", "reel": "make_reel.py"}
PREFIX = {"news": "news_", "tip": "tip_", "diesel": "diesel_", "reel": "reel"}
MAX_CAPTION, MAX_TAGS, MAX_JPEG = 2200, 30, 8 * 1024 * 1024
TIMEOUT = {"reel": 2400, "news": 600, "tip": 600, "diesel": 600}


class RenderError(RuntimeError):
    pass


class VerifyError(RuntimeError):
    pass


@dataclass
class Rendered:
    kind: str                       # news | tip | diesel | reel
    out_dir: Path
    images: List[Path] = field(default_factory=list)   # JPEGs in publish order (carousels)
    video: Optional[Path] = None                       # MP4 (reels)
    cover: Optional[Path] = None                       # reel cover image (first frame is used when None)
    caption: str = ""

    @property
    def media_type(self) -> str:
        return "reel" if self.kind == "reel" else "carousel"


def _run(cmd: List[str], env: dict, timeout: int, what: str) -> str:
    try:
        p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise RenderError(f"{what} timed out after {timeout}s")
    out = (p.stdout or "") + (p.stderr or "")
    if p.returncode != 0:
        tail = "\n".join(out.strip().splitlines()[-12:])
        raise RenderError(f"{what} failed (exit {p.returncode}): {redact(tail)[-1500:]}")
    return out


def ensure_music() -> None:
    """The reel's original music bed + intro hit are generated once per machine (cache/music.wav, cache/impact.wav)."""
    if not ((ROOT / "cache" / "music.wav").exists() and (ROOT / "cache" / "impact.wav").exists()):
        log("   generating the music bed (make_music.py)")
        _run([sys.executable, "make_music.py"], dict(os.environ), 600, "make_music.py")


def render(kind: str, content: dict, out_dir: Path) -> Rendered:
    """Render one post into out_dir, verify it and prepare publishable files. Raises RenderError / VerifyError."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.iterdir():
        if old.is_file():
            old.unlink()
    brand = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))["brand"]
    (out_dir / "content.json").write_text(json.dumps({"brand": brand, **content}, indent=1, ensure_ascii=False),
                                          encoding="utf-8")
    env = {**os.environ, "MTD_CONTENT": str(out_dir / "content.json"), "MTD_OUT": str(out_dir),
           "PYTHONIOENCODING": "utf-8"}
    if kind == "reel":
        ensure_music()
    log(f"   rendering {kind} ({SCRIPTS[kind]})")
    _run([sys.executable, SCRIPTS[kind]], env, TIMEOUT[kind], SCRIPTS[kind])
    verify(out_dir, env)
    return prepare(kind, out_dir, content)


def verify(out_dir: Path, env: dict) -> None:
    """The verify.py gate. Raises VerifyError with the failing checks."""
    try:
        out = _run([sys.executable, "verify.py"], env, 600, "verify.py")
    except RenderError as e:
        lines = [l for l in str(e).splitlines() if l.startswith(("BAD", "     ")) or "FAILED" in l]
        raise VerifyError("verify.py failed: " + (" | ".join(lines) or str(e))[:1500])
    if "ALL CHECKS PASSED" not in out:
        raise VerifyError("verify.py did not report ALL CHECKS PASSED")
    log("   verify.py: ALL CHECKS PASSED")


def _caption(out_dir: Path, kind: str) -> str:
    name = {"news": "news_caption.txt", "tip": "tip_caption.txt", "diesel": "diesel_caption.txt",
            "reel": "reel_caption.txt"}[kind]
    text = (out_dir / name).read_text(encoding="utf-8").strip()
    problems = []
    if len(text) > MAX_CAPTION:
        problems.append(f"caption is {len(text)} chars (Instagram max {MAX_CAPTION})")
    if len(re.findall(r"(?<!\w)#\w+", text)) > MAX_TAGS:
        problems.append(f"caption has more than {MAX_TAGS} hashtags")
    last_block = text.rpartition("\nCredits:\n")
    if not last_block[1]:
        problems.append("caption does not end with the media credits")
    if kind != "tip" and not re.search(r"^Source: .+", last_block[0].rstrip().rpartition("\n\n")[2], re.M):
        problems.append("caption has no source line right before the credits")
    if problems:
        raise VerifyError("; ".join(problems))
    return text


def _to_jpeg(png: Path) -> Path:
    from PIL import Image
    jpg = png.parent / "publish" / (png.stem + ".jpg")
    jpg.parent.mkdir(exist_ok=True)
    im = Image.open(png).convert("RGB")
    if im.size != (1080, 1350):
        raise VerifyError(f"{png.name} is {im.size[0]}x{im.size[1]}, expected 1080x1350")
    for q in (92, 88, 82):
        im.save(jpg, "JPEG", quality=q, optimize=True, progressive=False)
        if jpg.stat().st_size <= MAX_JPEG:
            return jpg
    raise VerifyError(f"{jpg.name} is over 8 MB")


def carousel_order(kind: str, out_dir: Path, cover_style: str = "A") -> List[Path]:
    """Slides in order: the chosen cover style, then every other slide of this post sorted by name."""
    pngs = sorted(out_dir.glob(f"{PREFIX[kind]}*.png"))
    covers = [p for p in pngs if "_01_cover" in p.name]
    chosen = [p for p in covers if p.name.endswith(f"style{cover_style}.png")] or covers[:1]
    rest = [p for p in pngs if p not in covers]
    return chosen + rest


def prepare(kind: str, out_dir: Path, content: dict) -> Rendered:
    r = Rendered(kind, out_dir, caption=_caption(out_dir, kind))
    if kind == "reel":
        vids = sorted(out_dir.glob("*.mp4"))
        if len(vids) != 1:
            raise VerifyError(f"expected one reel video, found {len(vids)}")
        r.video = vids[0]
        if r.video.stat().st_size > 300 * 1024 * 1024:
            raise VerifyError("reel is over 300 MB")
        return r
    style = (content.get(kind) or {}).get("cover_style", "A")
    slides = carousel_order(kind, out_dir, style)
    if not 2 <= len(slides) <= 10:
        raise VerifyError(f"carousel has {len(slides)} slides (Instagram needs 2-10)")
    r.images = [_to_jpeg(p) for p in slides]
    log(f"   {len(r.images)} slides ready: " + ", ".join(p.name for p in r.images))
    return r
