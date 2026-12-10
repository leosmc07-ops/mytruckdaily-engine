"""News carousel: 1080x1350 slides (cover in 2 styles, stat slides, optional "what this means for drivers" slide,
CTA). Content comes from CONTENT["news"]; slide count follows the content (5 for content.json)."""
import sys
from PIL import Image, ImageDraw
from common import *

S = 2                      # supersample factor
W, H = 1080 * S, 1350 * S
M = 80 * S                 # side margin
N = CONTENT.get("news", {})
TOTAL = 2 + len(N.get("slides", [])) + (1 if N.get("take") else 0)   # cover + stats + take + CTA
HL = {w.lower() for w in N.get("highlight", [])}                       # headline words drawn in amber


def s(v):
    return int(v * S)


class Canvas:
    """Wraps an RGBA canvas and records text boxes for the cut-off check."""
    def __init__(self, bg):
        self.im = bg.convert("RGB")
        self.d = ImageDraw.Draw(self.im, "RGBA")
        self.boxes = []

    def text(self, xy, t, f, fill, **kw):
        self.d.text(xy, t, font=f, fill=fill, **kw)
        self.boxes.append((t, self.d.textbbox(xy, t, font=f, **kw)))

    def lines(self, lines, f, x, y, fill, lh=1.08, highlight=None):
        step = int(f.size * lh)
        for ln in lines:
            cx = x
            words = ln.split(" ")
            for i, w in enumerate(words):
                tok = w + (" " if i < len(words) - 1 else "")
                key = "".join(c for c in w.lower() if c.isalnum() or c in "%$.-'")
                col = AMBER if highlight and key.strip(".") in highlight else fill
                self.text((cx, y), tok, f, col)
                cx += self.d.textlength(tok, font=f)
            y += step
        return y

    def paste(self, layer):
        self.im = Image.alpha_composite(self.im.convert("RGBA"), layer).convert("RGB")
        self.d = ImageDraw.Draw(self.im, "RGBA")

    def save(self, path, safe=40):
        bad = [(t, b) for t, b in self.boxes if b[0] < s(safe) or b[1] < s(safe) or b[2] > W - s(safe) or b[3] > H - s(safe)]
        body = [b for t, b in self.boxes if not t.startswith("Source") and t not in ("swipe",)]
        bad += [("overlaps footer", b) for b in body if b[1] < H - s(130) and b[3] > H - s(130)]
        if bad:
            raise SystemExit(f"{path.name}: text outside safe area: {bad}")
        out = self.im.convert("RGB").resize((W // S, H // S), Image.LANCZOS)
        for attempt in range(6):          # Explorer/thumbnailer can briefly lock files in an open preview folder
            try:
                out.save(path, optimize=True)
                break
            except OSError:
                if attempt == 5:
                    raise
                import time
                time.sleep(0.5 * (attempt + 1))
        print("saved", path.name)


def load_photo(spec, key):
    """Fetch a license-checked photo (Openverse or Commons) -> dict with path, focus and credit."""
    import media
    path, meta = media.get_photo(spec, key)
    return {"path": path, "fx": spec.get("fx", 0.5), "fy": spec.get("fy", 0.5), "meta": meta,
            "credit": "Photo: " + media.credit_line(meta, short=True)}


def photo_bg(ph, focus=None):
    img = cover(Image.open(ph["path"]), W, H, ph["fy"] if focus is None else focus, ph["fx"])
    return grade(img, sat=0.8, contrast=1.1, bright=0.9)


def label(c, x, y, text, color=AMBER, size=22, spacing=4):
    f = font("Montserrat", "Bold", s(size))
    w = tracked_len(c.d, text, f, s(spacing))
    tracked(c.d, (x, y), text, f, color, s(spacing))
    c.boxes.append((text, (x, y, x + w, y + f.size)))
    return w


def chip(c, x, y, text, bg=AMBER, fg=BLACK, size=22):
    f = font("Montserrat", "ExtraBold", s(size))
    tw = tracked_len(c.d, text, f, s(3))
    pad_x, h = s(18), s(size + 22)
    c.d.rounded_rectangle((x, y, x + tw + 2 * pad_x, y + h), radius=s(6), fill=bg)
    tracked(c.d, (x + pad_x, y + (h - f.size) // 2 - s(2)), text, f, fg, s(3))
    return tw + 2 * pad_x, h


def dots(c, idx, y, x_right=None, total=None):
    total = total or TOTAL
    r, gap, pill = s(5), s(10), s(30)
    widths = [pill if i == idx else 2 * r for i in range(total)]
    x = (x_right or W - M) - sum(widths) - gap * (total - 1)
    for i, w in enumerate(widths):
        col = AMBER if i == idx else (255, 255, 255, 90)
        c.d.rounded_rectangle((x, y - r, x + w, y + r), radius=r, fill=col)
        x += w + gap


def footer(c, idx, source=True, total=None, src_text=None, ph=None):
    y = H - s(92)
    c.d.line((M, y - s(30), W - M, y - s(30)), fill=(255, 255, 255, 40), width=s(2))
    f = font("Inter", "Medium", s(22))
    if source:
        c.text((M, y - s(4)), src_text or f"Source: {N['source']}", f, STEEL)
    dots(c, idx, y + s(9), total=total)


def top_bar(c, page=None, total=None, date=None):
    total = total or TOTAL
    lw, lh = logo(c.d, M, s(72), scale=0.9 * S)
    c.boxes.append(("logo", (M, s(72), M + lw, s(72) + lh)))
    f = font("Inter", "SemiBold", s(22))
    t = (date or N["date"]) if page is None else f"{page:02d} / {total:02d}"
    tw = c.d.textlength(t, font=f)
    if M + lw + s(30) > W - M - tw:
        raise SystemExit(f"header: wordmark ({lw // S}px) collides with '{t}'")
    c.text((W - M - tw, s(76)), t, f, STEEL_L)


# ---------------- slide 1, style A: full-bleed cinematic ----------------
def cover_a(photo):
    """Full-bleed photo, headline block at the top so the subject stays visible below."""
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 245)), (0.30, (8, 8, 9, 215)), (0.50, (8, 8, 9, 60)),
                             (0.72, (8, 8, 9, 0)), (0.86, (8, 8, 9, 150)), (1, (8, 8, 9, 245))]))
    top_bar(c)
    y = s(200)
    chip(c, M, y, N["kicker"])
    f, lines = fit_text(c.d, N["cover_headline"], "Inter", "Black", W - 2 * M, 3, s(112), s(70))
    yb = c.lines(lines, f, M, y + s(78), WHITE, 1.02, highlight=HL)
    sub_f, sub_lines = fit_text(c.d, N["cover_sub"], "Inter", "Medium", W - 2 * M - s(40), 3, s(34), s(26))
    c.lines(sub_lines, sub_f, M, yb + s(18), STEEL_L, 1.35)
    # footer with swipe cue
    y = H - s(92)
    fsw = font("Montserrat", "Bold", s(20))
    c.d.line((M, y - s(30), W - M, y - s(30)), fill=(255, 255, 255, 50), width=s(2))
    c.text((M, y - s(4)), f"Source: {N['source']}", font("Inter", "Medium", s(22)), STEEL_L)
    tw = tracked_len(c.d, "SWIPE", fsw, s(4))
    tracked(c.d, (W - M - tw - s(44), y - s(2)), "SWIPE", fsw, AMBER, s(4))
    c.boxes.append(("swipe", (W - M - tw - s(44), y - s(2), W - M, y + s(20))))
    ax = W - M - s(28)
    c.d.line((ax, y + s(10), ax + s(26), y + s(10)), fill=AMBER, width=s(3))
    c.d.polygon([(ax + s(28), y + s(10)), (ax + s(16), y + s(2)), (ax + s(16), y + s(18))], fill=AMBER)
    return c


# ---------------- slide 1, style B: editorial split (Bloomberg-ish) ----------------
def cover_b(photo):
    split = s(760)
    bg = Image.new("RGB", (W, H), BLACK)
    ph = grade(cover(Image.open(photo["path"]), W, split, photo["fy"], photo["fx"]), sat=0.75, contrast=1.12, bright=0.95)
    bg.paste(ph, (0, 0))
    c = Canvas(bg)
    c.paste(vgradient(W, H, [(0, (0, 0, 0, 170)), (0.14, (0, 0, 0, 0)), (0.44, (0, 0, 0, 30)),
                             (split / H, (10, 10, 11, 200)), (split / H + 0.001, (0, 0, 0, 0)), (1, (0, 0, 0, 0))]))
    top_bar(c)
    # amber rule + kicker row
    c.d.rectangle((0, split, W, split + s(8)), fill=AMBER)
    y = split + s(56)
    w = label(c, M, y, N["kicker"], AMBER, 22, 5)
    c.d.rectangle((M + w + s(18), y + s(4), M + w + s(20), y + s(22)), fill=STEEL)
    label(c, M + w + s(38), y, N["date"], STEEL, 22, 5)
    start = s(84)
    while True:
        f, lines = fit_text(c.d, N["cover_headline"], "Montserrat", "ExtraBold", W - 2 * M, 3, start, s(50))
        sub_f, sub_lines = fit_text(c.d, N["cover_sub"], "Inter", "Regular", W - 2 * M - s(60), 2, s(30), s(24))
        hb = y + s(60) + len(lines) * int(f.size * 1.1) + s(16) + len(sub_lines) * int(sub_f.size * 1.35)
        if hb < H - s(150) or start < s(52):
            break
        start -= s(4)
    yb = c.lines(lines, f, M, y + s(60), WHITE, 1.1, highlight=HL)
    c.lines(sub_lines, sub_f, M, yb + s(16), STEEL_L, 1.35)
    footer(c, 0, ph=photo)
    return c


# ---------------- slides 2-4: stat slides ----------------
def stat_slide(idx, sl, photo):
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 200)), (0.35, (8, 8, 9, 170)), (0.6, (8, 8, 9, 225)), (1, (8, 8, 9, 252))]))
    top_bar(c, page=idx + 1)
    y = s(330)
    c.d.rectangle((M, y, M + s(56), y + s(6)), fill=AMBER)
    label(c, M, y + s(32), sl["kicker"], AMBER, 24, 6)
    stat = sl["stat"].replace("-", "−")
    size = s(250)
    while c.d.textlength(stat, font=font("Inter", "Black", size)) > W - 2 * M:
        size -= s(6)
    c.text((M - s(6), y + s(80)), stat, font("Inter", "Black", size), WHITE)
    y2 = c.boxes[-1][1][3] + s(30)
    lf, ll = fit_text(c.d, sl["stat_label"], "Inter", "Bold", W - 2 * M, 2, s(44), s(32))
    y2 = c.lines(ll, lf, M, y2, AMBER, 1.2)
    c.d.line((M, y2 + s(34), W - M, y2 + s(34)), fill=(255, 255, 255, 50), width=s(2))
    bf, bl = fit_text(c.d, sl["body"], "Inter", "Medium", W - 2 * M - s(40), 4, s(40), s(30))
    c.lines(bl, bf, M, y2 + s(74), STEEL_L, 1.38)
    footer(c, idx, ph=photo)
    return c


# ---------------- "what this means for drivers" slide ----------------
def take_slide(idx, take, photo, total=None, src_text=None):
    """Three numbered points under a WHAT THIS MEANS label (same layout as the diesel takeaway slide)."""
    total = total or TOTAL
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 225)), (1, (8, 8, 9, 250))]))
    top_bar(c, page=idx + 1, total=total)
    y = s(220)
    label(c, M, y, take.get("label", "WHAT THIS MEANS"), AMBER, 22, 5)
    tf, tl = fit_text(c.d, take.get("title", "For drivers"), "Inter", "Black", W - 2 * M, 2, s(84), s(56))
    yy = c.lines(tl, tf, M, y + s(46), WHITE, 1.04) + s(70)
    bf = font("Inter", "Medium", s(32))
    for i, pt in enumerate(take["points"][:3]):
        c.text((M, yy), f"0{i + 1}", font("Inter", "Black", s(40)), AMBER)
        hf, hl = fit_text(c.d, pt["title"], "Inter", "Bold", W - 2 * M - s(90), 1, s(36), s(28))
        c.text((M + s(90), yy + s(4)), hl[0], hf, WHITE)
        lines = balance(c.d, pt["body"], bf, W - 2 * M - s(90))
        yy = c.lines(lines, bf, M + s(90), yy + s(60), STEEL_L, 1.36) + s(44)
    if yy > H - s(150):
        raise SystemExit(f"take slide: points run into the footer ({yy // S}px)")
    footer(c, idx, total=total, src_text=src_text, ph=photo)
    return c


# ---------------- last slide: CTA ----------------
def cta_slide(photo, title=None, body=None, src_text=None, total=None, highlight=None):
    total = total or TOTAL
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 215)), (0.5, (8, 8, 9, 200)), (1, (8, 8, 9, 250))]))
    top_bar(c, page=total, total=total)
    y = s(400)
    hl = {w.lower() for w in (highlight if highlight is not None else N.get("cta_highlight", []))}
    tf, tl = fit_text(c.d, title or N["cta_title"], "Inter", "Black", W - 2 * M, 3, s(104), s(60))
    y = c.lines(tl, tf, M, y, WHITE, 1.04, highlight=hl)
    bf, bl = fit_text(c.d, body or N["cta_body"], "Inter", "Medium", W - 2 * M - s(60), 3, s(38), s(28))
    y = c.lines(bl, bf, M, y + s(30), STEEL_L, 1.38)
    # follow pill
    fb = font("Montserrat", "ExtraBold", s(30))
    t = f"FOLLOW  {CONTENT['brand']['handle'].upper()}"
    tw = c.d.textlength(t, font=fb)
    by = y + s(60)
    c.d.rounded_rectangle((M, by, M + tw + s(80), by + s(92)), radius=s(46), fill=AMBER)
    c.text((M + s(40), by + s(28)), t, fb, BLACK)
    # action row
    fa = font("Inter", "SemiBold", s(28))
    ay = by + s(150)
    for i, (icon, txt) in enumerate([("save", "Save for later"), ("share", "Send to your fleet")]):
        ax = M + i * s(400)
        if icon == "save":
            c.d.polygon([(ax, ay), (ax + s(28), ay), (ax + s(28), ay + s(36)), (ax + s(14), ay + s(26)), (ax, ay + s(36))], outline=AMBER, width=s(3))
        else:
            c.d.polygon([(ax, ay + s(16)), (ax + s(34), ay), (ax + s(22), ay + s(36)), (ax + s(16), ay + s(22))], outline=AMBER, width=s(3))
        c.text((ax + s(50), ay + s(2)), txt, fa, WHITE)
    # source line (media credits live only in the caption)
    y = H - s(92)
    c.d.line((M, y - s(30), W - M, y - s(30)), fill=(255, 255, 255, 40), width=s(2))
    c.text((M, y - s(4)), src_text or f"Source: {N['source']}", font("Inter", "Medium", s(22)), STEEL)
    dots(c, total - 1, y + s(9), total=total)
    return c


DEFAULT_TAGS = "#trucking #freight #truckers #logistics #supplychain #cdl #owneroperator"


def write_caption(path, title, body, keys, source, hashtags=None):
    """Caption: title, body, hashtags, then the source and the media credits at the very end."""
    import media
    lines = [title, "", body, "", hashtags or DEFAULT_TAGS, ""]
    if source:
        lines += [f"Source: {source}", ""]
    lines += media.caption_credits(keys)          # media credits: bottom of the caption only
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if path.parent == PREVIEW:
        media.save_post_media(path.name, keys)
    print("saved", path.name)


def main(test=False):
    specs = [("cover", N["cover_photo"])] + [(f"s{i}", sl["photo"]) for i, sl in enumerate(N["slides"])]
    if N.get("take"):
        specs.append(("take", N["take"].get("photo") or N["cta_photo"]))
    specs.append(("cta", N["cta_photo"]))
    ph = {k: load_photo(sp, f"news:{k}") for k, sp in specs}
    for k, p in ph.items():
        print(f"  {k}: {p['credit']}")
    out = CACHE / "_test" if test else PREVIEW
    out.mkdir(exist_ok=True)
    cover_a(ph["cover"]).save(out / "news_01_cover_styleA.png")
    cover_b(ph["cover"]).save(out / "news_01_cover_styleB.png")
    for i, sl in enumerate(N["slides"]):
        stat_slide(i + 1, sl, ph[f"s{i}"]).save(out / f"news_{i + 2:02d}.png")
    if N.get("take"):
        take_slide(TOTAL - 2, N["take"], ph["take"]).save(out / f"news_{TOTAL - 1:02d}_take.png")
    cta_slide(ph["cta"]).save(out / f"news_{TOTAL:02d}_cta.png")
    write_caption(out / "news_caption.txt", N.get("caption_title") or N["cover_headline"], N["caption_body"],
                  list(dict.fromkeys(f"news:{k}" for k, _ in specs)),
                  f"{N['source']}, \"{N['source_title']}\" ({N['source_url']})", N.get("hashtags"))


if __name__ == "__main__":
    main(test="--test" in sys.argv)
