"""Dispatch / business tip carousel: cover + 3 numbered tip slides + CTA, 1080x1350, same look as the news carousel.
Content comes from CONTENT["tip"] (written by the engine). Tips carry no figures, so there is no source line."""
import sys
from PIL import Image
from common import *
from make_news import Canvas, s, W, H, M, label, chip, footer, top_bar, photo_bg, load_photo, cta_slide, write_caption

T = CONTENT.get("tip", {})
TOTAL = 2 + len(T.get("points", []))
FOOT = T.get("footer", "My Truck Daily · Dispatch desk")


def cover(photo):
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 245)), (0.30, (8, 8, 9, 215)), (0.50, (8, 8, 9, 60)),
                             (0.72, (8, 8, 9, 0)), (0.86, (8, 8, 9, 150)), (1, (8, 8, 9, 245))]))
    top_bar(c, date=T["date"])
    y = s(200)
    chip(c, M, y, T["kicker"])
    f, lines = fit_text(c.d, T["cover_headline"], "Inter", "Black", W - 2 * M, 3, s(112), s(70))
    yb = c.lines(lines, f, M, y + s(78), WHITE, 1.02, highlight={w.lower() for w in T.get("highlight", [])})
    sub_f, sub_lines = fit_text(c.d, T["cover_sub"], "Inter", "Medium", W - 2 * M - s(40), 3, s(34), s(26))
    c.lines(sub_lines, sub_f, M, yb + s(18), STEEL_L, 1.35)
    y = H - s(92)
    fsw = font("Montserrat", "Bold", s(20))
    c.d.line((M, y - s(30), W - M, y - s(30)), fill=(255, 255, 255, 50), width=s(2))
    c.text((M, y - s(4)), FOOT, font("Inter", "Medium", s(22)), STEEL_L)
    tw = tracked_len(c.d, "SWIPE", fsw, s(4))
    tracked(c.d, (W - M - tw - s(44), y - s(2)), "SWIPE", fsw, AMBER, s(4))
    c.boxes.append(("swipe", (W - M - tw - s(44), y - s(2), W - M, y + s(20))))
    ax = W - M - s(28)
    c.d.line((ax, y + s(10), ax + s(26), y + s(10)), fill=AMBER, width=s(3))
    c.d.polygon([(ax + s(28), y + s(10)), (ax + s(16), y + s(2)), (ax + s(16), y + s(18))], fill=AMBER)
    return c


def point_slide(idx, n, pt, photo):
    """Big step number, the tip's title in amber, then the explanation."""
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 205)), (0.35, (8, 8, 9, 180)), (0.6, (8, 8, 9, 228)), (1, (8, 8, 9, 252))]))
    top_bar(c, page=idx + 1, total=TOTAL)
    y = s(300)
    c.d.rectangle((M, y, M + s(56), y + s(6)), fill=AMBER)
    label(c, M, y + s(32), f"TIP {n} OF {len(T['points'])}", AMBER, 24, 6)
    c.text((M - s(6), y + s(80)), f"0{n}", font("Inter", "Black", s(220)), WHITE)
    y2 = c.boxes[-1][1][3] + s(30)
    tf, tl = fit_text(c.d, pt["title"], "Inter", "ExtraBold", W - 2 * M, 2, s(64), s(44))
    y2 = c.lines(tl, tf, M, y2, AMBER, 1.12)
    c.d.line((M, y2 + s(30), W - M, y2 + s(30)), fill=(255, 255, 255, 50), width=s(2))
    bf, bl = fit_text(c.d, pt["body"], "Inter", "Medium", W - 2 * M - s(40), 5, s(40), s(30))
    c.lines(bl, bf, M, y2 + s(70), STEEL_L, 1.38)
    footer(c, idx, total=TOTAL, src_text=FOOT, ph=photo)
    return c


def main(test=False):
    specs = [("cover", T["cover_photo"])] + [(f"p{i}", sp) for i, sp in enumerate(T["point_photos"])] + \
            [("cta", T["cta_photo"])]
    ph = {k: load_photo(sp, f"tip:{k}") for k, sp in specs}
    for k, p in ph.items():
        print(f"  {k}: {p['credit']}")
    out = CACHE / "_test" if test else PREVIEW
    out.mkdir(exist_ok=True)
    cover(ph["cover"]).save(out / "tip_01_cover.png")
    for i, pt in enumerate(T["points"]):
        point_slide(i + 1, i + 1, pt, ph[f"p{i % len(T['point_photos'])}"]).save(out / f"tip_{i + 2:02d}.png")
    cta_slide(ph["cta"], T["cta_title"], T["cta_body"], src_text=FOOT, total=TOTAL,
              highlight=T.get("cta_highlight", [])).save(out / f"tip_{TOTAL:02d}_cta.png")
    write_caption(out / "tip_caption.txt", T.get("caption_title") or T["cover_headline"], T["caption_body"],
                  list(dict.fromkeys(f"tip:{k}" for k, _ in specs)), None, T.get("hashtags"))


if __name__ == "__main__":
    main(test="--test" in sys.argv)
