"""Scouting helper: contact sheets of Pixabay videos/images for a query (for picking assets by eye).

  python scout_pixabay.py videos <name> "<query>"      -> cache/scout_pb/<name>.png + .json
  python scout_pixabay.py images <name> "<query>" [vertical|horizontal]
"""
import sys, io, json
from PIL import Image, ImageDraw
import media
from common import font, CACHE

OUT = CACHE / "scout_pb"
OUT.mkdir(exist_ok=True)


def sheet(name, items):
    cols, cw, ch = 6, 300, 250
    rows_n = (len(items) + cols - 1) // cols
    im = Image.new("RGB", (cols * cw, max(rows_n, 1) * ch), (20, 20, 20))
    d = ImageDraw.Draw(im)
    f = font("Inter", "Bold", 14)
    for k, it in enumerate(items):
        x, y = (k % cols) * cw, (k // cols) * ch
        try:
            t = Image.open(io.BytesIO(media._get(it["thumb"]).content)).convert("RGB")
            t.thumbnail((cw - 10, ch - 50))
            im.paste(t, (x + 5, y + 5))
        except Exception:
            d.text((x + 5, y + 80), "thumb failed", font=f, fill=(150, 150, 150))
        d.text((x + 5, y + ch - 42), f"{k} #{it['id']} {it['dims']}", font=f, fill=(255, 200, 0))
        d.text((x + 5, y + ch - 22), it["tags"][:38], font=f, fill=(200, 200, 200))
    im.save(OUT / f"{name}.png")
    (OUT / f"{name}.json").write_text(json.dumps(items, indent=1), encoding="utf-8")
    for k, it in enumerate(items):
        print(k, it["id"], it["dims"], it.get("dur", ""), "|", it["tags"][:70], "|", it["user"])


def videos(name, q):
    items = []
    for h in media.pixabay_search_videos(q, per_page=36):
        big = max((v for v in h["videos"].values() if v.get("url")), key=lambda v: v["width"] * v["height"])
        items.append({"id": h["id"], "thumb": h["videos"]["medium"].get("thumbnail") or big.get("thumbnail"),
                      "dims": f"{big['width']}x{big['height']} {h['duration']}s", "dur": h["duration"],
                      "tags": h["tags"], "user": h["user"]})
    sheet(name, items)


def images(name, q, orientation="all"):
    items = []
    for h in media.pixabay_search_images(q, per_page=36, orientation=orientation):
        items.append({"id": h["id"], "thumb": h["webformatURL"], "dims": f"{h['imageWidth']}x{h['imageHeight']}",
                      "tags": h["tags"], "user": h["user"]})
    sheet(name, items)


if __name__ == "__main__":
    kind, name, q = sys.argv[1:4]
    if kind == "videos":
        videos(name, q)
    else:
        images(name, q, sys.argv[4] if len(sys.argv) > 4 else "all")
