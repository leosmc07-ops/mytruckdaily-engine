"""Shared helpers: fonts, brand colors, drawing utilities.

The engine runs each renderer in its own process with MTD_CONTENT (generated content JSON) and MTD_OUT (output
folder). Without them the renderers read content.json and write to preview/, exactly as before."""
import json, os, pathlib, re
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = pathlib.Path(__file__).resolve().parent
FONTS = ROOT / "assets" / "fonts"
CACHE = ROOT / "cache"
PREVIEW = pathlib.Path(os.environ.get("MTD_OUT") or ROOT / "preview")
CONTENT_PATH = pathlib.Path(os.environ.get("MTD_CONTENT") or ROOT / "content.json")
CACHE.mkdir(exist_ok=True)
PREVIEW.mkdir(parents=True, exist_ok=True)

# Brand palette
BLACK = (10, 10, 11)
INK = (18, 19, 22)
PANEL = (24, 26, 30)
AMBER = (255, 176, 0)
AMBER_D = (214, 140, 0)
STEEL = (139, 150, 163)
STEEL_L = (199, 206, 214)
WHITE = (246, 247, 248)
GREEN = (52, 199, 120)
RED = (255, 92, 92)

CONTENT = json.loads(CONTENT_PATH.read_text(encoding="utf-8"))
UA = {"User-Agent": "Mozilla/5.0 (mytruckdaily-preview)"}


def font(family="Inter", weight="Bold", size=40):
    return ImageFont.truetype(str(FONTS / f"{family}-{weight}.ttf"), size)


# ---------- drawing ----------
def cover(img, w, h, focus_y=0.5, focus_x=0.5):
    """Scale+crop image to fill w x h; focus_x/focus_y place the crop window (0..1)."""
    img = img.convert("RGB")
    s = max(w / img.width, h / img.height)
    img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    x = int((img.width - w) * focus_x)
    y = int((img.height - h) * focus_y)
    return img.crop((x, y, x + w, y + h))


def vgradient(w, h, stops):
    """stops: list of (pos 0..1, (r,g,b,a)). Returns RGBA image."""
    import numpy as np
    ys = np.linspace(0, 1, h)
    arr = np.zeros((h, 4))
    pos = [s[0] for s in stops]
    for c in range(4):
        arr[:, c] = np.interp(ys, pos, [s[1][c] for s in stops])
    arr = np.repeat(arr[:, None, :], w, axis=1).astype("uint8")
    return Image.fromarray(arr, "RGBA")


def grade(img, sat=0.85, contrast=1.08, bright=0.92):
    from PIL import ImageEnhance
    img = ImageEnhance.Color(img).enhance(sat)
    img = ImageEnhance.Contrast(img).enhance(contrast)
    return ImageEnhance.Brightness(img).enhance(bright)


def wrap(draw, text, fnt, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=fnt) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def balance(draw, text, f, max_w):
    """Wrap with the narrowest width that keeps the same line count (no orphans)."""
    lines = wrap(draw, text, f, max_w)
    n = len(lines)
    if n < 2:
        return lines
    lo, hi = max_w * 0.4, max_w
    for _ in range(18):
        mid = (lo + hi) / 2
        if len(wrap(draw, text, f, mid)) <= n:
            hi = mid
        else:
            lo = mid
    return wrap(draw, text, f, hi)


def fit_text(draw, text, family, weight, max_w, max_lines, start, min_size=30):
    """Largest font size where text wraps into <= max_lines balanced lines and every word fits."""
    size = start
    while size >= min_size:
        f = font(family, weight, size)
        lines = wrap(draw, text, f, max_w)
        if len(lines) <= max_lines and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, balance(draw, text, f, max_w)
        size -= 2
    f = font(family, weight, min_size)
    return f, balance(draw, text, f, max_w)


def draw_lines(draw, lines, fnt, x, y, fill, lh=1.08, highlight=None, hl_fill=AMBER, tracking=0):
    """Draw lines; words in `highlight` set drawn in hl_fill. Returns bottom y."""
    asc, desc = fnt.getmetrics()
    step = int(fnt.size * lh)
    for line in lines:
        cx = x
        for i, word in enumerate(line.split(" ")):
            token = word + (" " if i < len(line.split(" ")) - 1 else "")
            clean = re.sub(r"[^\w%$.-]", "", word).lower()
            col = hl_fill if highlight and clean in highlight else fill
            draw.text((cx, y), token, font=fnt, fill=col)
            cx += draw.textlength(token, font=fnt)
        y += step
    return y


def tracked(draw, xy, text, fnt, fill, spacing):
    """Letter-spaced text (for small caps labels). Returns width."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + spacing
    return x - xy[0] - spacing


def tracked_len(draw, text, fnt, spacing):
    return sum(draw.textlength(c, font=fnt) for c in text) + spacing * (len(text) - 1)


def wordmark_parts():
    """Brand wordmark from content.json: (primary part in Black weight, accent part in amber Medium)."""
    b = CONTENT["brand"]
    if b.get("wordmark"):
        return tuple(b["wordmark"])
    head, _, tail = b["name"].upper().rpartition(" ")
    return head, tail


def logo(draw, x, y, scale=1.0, color=WHITE):
    """Brand wordmark (MY TRUCK DAILY): amber block + tracked type. Returns (w, h)."""
    s = scale
    p1, p2 = wordmark_parts()
    bh = int(34 * s)
    draw.rounded_rectangle((x, y, x + int(12 * s), y + bh), radius=int(2 * s), fill=AMBER)
    draw.rounded_rectangle((x + int(17 * s), y + int(10 * s), x + int(23 * s), y + bh), radius=int(2 * s), fill=AMBER)
    f = font("Montserrat", "Black", int(30 * s))
    w1 = tracked(draw, (x + int(34 * s), y + int(1 * s)), p1, f, color, int(3 * s))
    f2 = font("Montserrat", "Medium", int(30 * s))
    w2 = tracked(draw, (x + int(34 * s) + w1 + int(12 * s), y + int(1 * s)), p2, f2, AMBER, int(3 * s))
    return int(34 * s) + w1 + int(12 * s) + w2, bh
