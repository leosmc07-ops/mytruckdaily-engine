"""Scouting helper: contact sheets of license-safe Commons images for a query (for picking assets by eye)."""
import sys, io, json, time, re
import requests
from PIL import Image, ImageDraw
import media
from common import font, CACHE

OUT = CACHE / "scout_cm"
OUT.mkdir(exist_ok=True)


def thumbs(titles, width=330):
    out = {}
    for i in range(0, len(titles), 40):
        r = media._get("https://en.wikipedia.org/w/api.php", params={"action": "query", "format": "json",
                       "titles": "|".join(titles[i:i + 40]), "prop": "imageinfo", "iiprop": "url", "iiurlwidth": width})
        for p in r.json()["query"]["pages"].values():
            if "imageinfo" in p:
                out[p["title"]] = p["imageinfo"][0].get("thumburl")
    return out


def scout(name, query, min_w=2400):
    titles = media.commons_search(query + " filetype:bitmap", 60)
    info = media.commons_info(titles)
    keep = [(t, i) for t, i in info.items() if media.license_ok(i["license"]) and (i["width"] or 0) >= min_w]
    keep = keep[:24]
    th = thumbs([t for t, _ in keep])
    sheet = Image.new("RGB", (6 * 260, 4 * 210), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    rows = []
    for k, (t, i) in enumerate(keep):
        x, y = (k % 6) * 260, (k // 6) * 210
        try:
            im = Image.open(io.BytesIO(media._get(th[t]).content)).convert("RGB")
            im.thumbnail((250, 170))
            sheet.paste(im, (x + 5, y + 5))
        except Exception as e:
            d.text((x + 5, y + 60), "thumb failed", font=font("Inter", "Bold", 14), fill=(150, 150, 150))
        d.text((x + 5, y + 180), f"{k} {i['license'][:12]} {i['width']}x{i['height']}", font=font("Inter", "Bold", 14), fill=(255, 200, 0))
        rows.append({"k": k, "title": t, "license": i["license"], "w": i["width"], "h": i["height"], "author": i["author"][:60]})
        time.sleep(0.4)
    sheet.save(OUT / f"{name}.png")
    (OUT / f"{name}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    for r in rows:
        print(r["k"], r["license"], f"{r['w']}x{r['h']}", "|", r["title"][5:85], "|", r["author"][:30])


if __name__ == "__main__":
    scout(sys.argv[1], sys.argv[2])
