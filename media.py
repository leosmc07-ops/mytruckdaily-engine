"""Media sources. Primary: Pixabay videos + images API (needs PIXABAY_API_KEY; responses and files cached 24h,
credited in the caption only). Backup only (keyless): Openverse (images) + Wikimedia Commons (images/videos).

For backup sources only CC0, Public Domain (PDM) and CC BY licenses are accepted. Every asset used is recorded in
cache/credits.json with title, author, license and source URL; credits go only at the bottom of the caption.
commons.wikimedia.org is unreachable on this network, so Commons search goes through api.wikimedia.org and
file metadata through en.wikipedia.org's shared-repository API; files come from upload.wikimedia.org.
"""
import json, re, time, html, hashlib
import requests
from common import CACHE

UA = {"User-Agent": "mytruckdaily-preview/0.1 (local preview renderer)"}
CREDITS = CACHE / "credits.json"
ALLOWED = re.compile(r"^(cc0|pdm|public domain|cc by(?![- ]?(sa|nc|nd))[\w .-]*)$", re.I)


def _get(url, headers=None, tries=6, **kw):
    """GET with polite backoff; honours Retry-After (capped) on 429/5xx."""
    for i in range(tries):
        r = requests.get(url, headers={**UA, **(headers or {})}, timeout=300, **kw)
        if r.status_code == 429 or r.status_code >= 500:
            wait = min(int(r.headers.get("retry-after", 0) or 0) or 15 * (i + 1), 660)
            print(f"    rate limited by {url.split('/')[2]}, waiting {wait}s", flush=True)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r
    r.raise_for_status()


def _clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()
    return re.sub(r"\s+", " ", s)


def clean_author(a):
    """Tidy scraped author strings, e.g. drop a trailing username echo ("Jane Doe janedoe")."""
    a = _clean(a)
    parts = a.split()
    if len(parts) >= 3 and parts[-1].islower() and parts[-1].isalnum() and parts[0].lower() in parts[-1]:
        a = " ".join(parts[:-1])
    return a


def license_ok(lic):
    return bool(ALLOWED.match((lic or "").strip()))


def norm_license(lic, version=None):
    l = (lic or "").strip().lower()
    if l in ("cc0", "cc0 1.0"):
        return "CC0"
    if l in ("pdm", "public domain", "pd"):
        return "Public Domain"
    if l.startswith("cc by") or l == "by":
        v = version or (re.findall(r"\d\.\d", l) or [""])[0]
        return f"CC BY {v}".strip()
    return lic


# ---------------- credits registry ----------------
def load_credits():
    return json.loads(CREDITS.read_text(encoding="utf-8")) if CREDITS.exists() else {}


def record(key, **meta):
    c = load_credits()
    c[key] = meta
    CREDITS.write_text(json.dumps(c, indent=1, ensure_ascii=False), encoding="utf-8")
    return meta


def credit_line(meta, short=False):
    author = clean_author(meta.get("author") or "Unknown")
    if meta.get("via") == "Pixabay":
        # Pixabay's recommended attribution wording ("Photo by X from Pixabay")
        return f"{author} / Pixabay" if short else f"{'Video' if meta.get('kind') == 'video' else 'Photo'} by {author} from Pixabay"
    if meta["license"] in ("CC0", "Public Domain"):
        return f"{author} ({meta['license']})" if short else f"\"{meta['title']}\" by {author}, {meta['license']}, via {meta['via']}"
    return f"{author}, {meta['license']}" if short else f"\"{meta['title']}\" by {author}, {meta['license']}, via {meta['via']}"


# ---------------- caption credits (default: credits live ONLY at the bottom of the caption) ----------------
# No media credit is ever drawn on a slide or in a video. Preference order for media: Pixabay > CC0/Public Domain
# > CC BY. Every CC BY item must carry full attribution (title, author, license + link, source) in the caption.
POST_MEDIA = CACHE / "post_media.json"


def license_rank(meta):
    if meta.get("via") == "Pixabay":
        return 0
    return 1 if meta["license"] in ("CC0", "Public Domain") else 2


def is_cc_by(meta):
    return meta.get("via") != "Pixabay" and meta["license"].startswith("CC BY")


def cc_license_url(lic):
    v = (re.findall(r"\d\.\d", lic) or ["4.0"])[0]
    return f"https://creativecommons.org/licenses/by/{v}/"


def caption_credits(keys, extra=()):
    """Bottom-of-caption credit lines for the media behind `keys` (credit-registry keys), Pixabay first."""
    cr = load_credits()
    metas = [cr[k] for k in dict.fromkeys(keys)]
    lines = []
    for kind, label in (("video", "Footage"), ("image", "Photos")):
        users = list(dict.fromkeys(clean_author(m["author"]) for m in metas
                                   if m.get("via") == "Pixabay" and m.get("kind", "image") == kind))
        if users:
            lines.append(f"{label}: Pixabay ({', '.join(users)})")
    for m in sorted((m for m in metas if m.get("via") != "Pixabay"), key=license_rank):
        what = "Footage" if m.get("kind") == "video" else "Photo"
        author = clean_author(m.get("author") or "Unknown")
        if is_cc_by(m):
            lines.append(f"{what}: \"{m['title']}\" by {author}, {m['license']} ({cc_license_url(m['license'])}), "
                         f"via {m['via']}: {m['source']}")
        else:
            lines.append(f"{what}: \"{m['title']}\" by {author} ({m['license']}, via {m['via']})")
    return ["Credits:"] + lines + list(extra)


def save_post_media(caption_name, keys):
    """Record which media a caption must credit (verify.py checks every one is in the caption)."""
    data = json.loads(POST_MEDIA.read_text(encoding="utf-8")) if POST_MEDIA.exists() else {}
    data[caption_name] = list(dict.fromkeys(keys))
    POST_MEDIA.write_text(json.dumps(data, indent=1), encoding="utf-8")


# ---------------- Commons ----------------
def commons_search(q, limit=50):
    r = _get("https://api.wikimedia.org/core/v1/commons/search/page", params={"q": q, "limit": limit})
    return [p["key"].replace("_", " ") for p in r.json()["pages"]]


def commons_info(titles):
    out = {}
    for i in range(0, len(titles), 40):
        r = _get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "format": "json", "titles": "|".join(titles[i:i + 40]), "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata", "iiextmetadatafilter": "LicenseShortName|Artist|LicenseUrl|ObjectName"})
        for p in r.json()["query"]["pages"].values():
            if "imageinfo" in p:
                ii = p["imageinfo"][0]
                em = ii.get("extmetadata", {})
                out[p["title"]] = {
                    "url": ii["url"].split("?")[0], "page": ii.get("descriptionurl"), "width": ii.get("width"), "height": ii.get("height"),
                    "duration": ii.get("duration"), "mime": ii.get("mime"),
                    "license": em.get("LicenseShortName", {}).get("value", ""),
                    "author": _clean(em.get("Artist", {}).get("value", "")),
                    "name": _clean(em.get("ObjectName", {}).get("value", "")) or p["title"][5:],
                }
        time.sleep(0.5)
    return out


def commons_video_url(info, height=2160):
    """Best transcode URL at or below `height` (falls back to original)."""
    url = info["url"]
    m = re.match(r"https://upload\.wikimedia\.org/wikipedia/commons/(\w)/(\w\w)/(.+)$", url)
    if not m:
        return url
    a, ab, name = m.groups()
    for h in (2160, 1440, 1080):
        if h > height or h > (info.get("height") or 0) + 8:
            continue
        t = f"https://upload.wikimedia.org/wikipedia/commons/transcoded/{a}/{ab}/{name}/{name}.{h}p.vp9.webm"
        try:
            if requests.head(t, headers=UA, timeout=20, allow_redirects=True).status_code == 200:
                return t
        except requests.RequestException:
            pass
    return url


def commons_asset(title, key=None):
    """Metadata + license check for one Commons file; records credit. Returns info dict."""
    info = commons_info([title])[title]
    if not license_ok(info["license"]):
        raise ValueError(f"license not allowed: {title} ({info['license']})")
    record(key or title, title=info["name"], author=info["author"] or "Unknown",
           license=norm_license(info["license"]), source=info["page"], via="Wikimedia Commons")
    return info


# ---------------- Openverse ----------------
def openverse_search(q, page_size=20, **filters):
    params = {"q": q, "license": "cc0,pdm,by", "page_size": page_size, "mature": "false"}
    params.update(filters)
    r = _get("https://api.openverse.org/v1/images/", params=params)
    out = []
    for x in r.json().get("results", []):
        if not license_ok(x["license"]) and x["license"] not in ("by",):
            continue
        out.append(x)
    return out


def openverse_get(ov_id):
    return _get(f"https://api.openverse.org/v1/images/{ov_id}/").json()


def openverse_image(ov_id, key=None):
    """Download an Openverse image by id, record its credit, return local path."""
    x = openverse_get(ov_id)
    if x["license"] not in ("cc0", "pdm", "by"):
        raise ValueError(f"license not allowed: {ov_id} ({x['license']})")
    out = CACHE / f"ov_{ov_id}.jpg"
    if not out.exists():
        m = re.search(r"commons\.wikimedia\.org/wiki/(File:[^?#]+)", x.get("foreign_landing_url") or "")
        if x.get("source") == "wikimedia" and m:
            # Wikimedia-hosted: fetch a 2400px rendition instead of the multi-MB original
            from urllib.parse import unquote
            title = unquote(m.group(1)).replace("_", " ")
            r = _get("https://en.wikipedia.org/w/api.php", params={"action": "query", "format": "json", "titles": title,
                     "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 2400})
            ii = next(iter(r.json()["query"]["pages"].values()))["imageinfo"][0]
            out.write_bytes(_get(ii.get("thumburl") or ii["url"]).content)
        else:
            out.write_bytes(_get(x["url"]).content)
    record(key or f"openverse:{ov_id}", title=_clean(x.get("title")) or "Untitled", author=_clean(x.get("creator")) or "Unknown",
           license=norm_license(x["license"], x.get("license_version")), source=x.get("foreign_landing_url"),
           via=f"Openverse / {x.get('source', '').title()}")
    return out


def commons_image(title, key=None, width=2400):
    info = commons_asset(title, key)
    out = CACHE / f"cm_{hashlib.md5(title.encode()).hexdigest()[:10]}.jpg"
    if not out.exists():
        r = _get("https://en.wikipedia.org/w/api.php", params={"action": "query", "format": "json", "titles": title,
                 "prop": "imageinfo", "iiprop": "url", "iiurlwidth": width})
        p = next(iter(r.json()["query"]["pages"].values()))
        out.write_bytes(_get(p["imageinfo"][0].get("thumburl") or p["imageinfo"][0]["url"]).content)
    return out


def get_photo(spec, key):
    """spec: {"pixabay": id} (primary) with optional {"openverse": id} / {"commons": "File:..."} backup.
    Returns (path, credit_meta)."""
    if spec.get("pixabay"):
        try:
            return pixabay_image(spec["pixabay"], key), load_credits()[key]
        except Exception as e:
            if not (spec.get("openverse") or spec.get("commons")):
                raise
            print(f"    pixabay image {spec['pixabay']} failed ({e}); using backup source", flush=True)
    if spec.get("openverse"):
        path = openverse_image(spec["openverse"], key)
    else:
        path = commons_image(spec["commons"], key)
    return path, load_credits()[key]


def get_video(spec, key):
    """spec: {"pixabay": id} (primary) with optional {"commons": "File:..."} backup. Returns (path, credit_meta)."""
    if spec.get("pixabay"):
        try:
            return pixabay_video(spec["pixabay"], key), load_credits()[key]
        except Exception as e:
            if not spec.get("commons"):
                raise
            print(f"    pixabay video {spec['pixabay']} failed ({e}); using Commons backup", flush=True)
    p, _ = commons_video(spec["commons"], key)
    return p, load_credits()[key]


# ---------------- Pixabay (primary source) ----------------
# Pixabay Content License: free to use, attribution not required; we still credit creators at the bottom of the caption.
# API terms: cache responses for 24h and don't hotlink, so API JSON and downloaded files both expire after 24h.
PB_DIR = CACHE / "pixabay"
PB_TTL = 24 * 3600
PB_LICENSE = "Pixabay Content License"


def _pb_fresh(p):
    return p.exists() and time.time() - p.stat().st_mtime < PB_TTL


def _pb_api(endpoint, **params):
    """Cached (24h) Pixabay API call. The key comes from PIXABAY_API_KEY and is never written to disk."""
    import os
    PB_DIR.mkdir(exist_ok=True)
    tag = hashlib.md5((endpoint + json.dumps(params, sort_keys=True)).encode()).hexdigest()[:16]
    cp = PB_DIR / f"api_{tag}.json"
    if _pb_fresh(cp):
        return json.loads(cp.read_text(encoding="utf-8"))
    key = os.environ.get("PIXABAY_API_KEY")
    if not key:
        raise RuntimeError("PIXABAY_API_KEY is not set")
    r = _get(f"https://pixabay.com/api/{endpoint}", params={"key": key, "safesearch": "true", **params})
    data = r.json()
    cp.write_text(json.dumps(data), encoding="utf-8")
    return data


def pixabay_search_videos(q, per_page=50, min_width=1920, **kw):
    return _pb_api("videos/", q=q, per_page=per_page, min_width=min_width, video_type="film", **kw)["hits"]


def pixabay_search_images(q, per_page=50, min_width=1080, **kw):
    hits = _pb_api("", q=q, per_page=per_page, min_width=min_width, image_type="photo", **kw)["hits"]
    return [h for h in hits if not h.get("isAiGenerated")]


def _pb_title(h):
    t = h.get("heading") or h.get("name") or ""
    t = re.sub(r"\s+(photo|image|video|footage|stock video)$", "", t.strip(), flags=re.I)
    return t or ", ".join(h["tags"].split(", ")[:3]).title()


def _pb_record(key, h, kind):
    return record(key, title=_pb_title(h), author=h["user"], license=PB_LICENSE, source=h["pageURL"],
                  via="Pixabay", pixabay_id=h["id"], kind=kind)


def _pb_download(url, out):
    if not _pb_fresh(out):
        tmp = out.with_suffix(out.suffix + ".part")
        with requests.get(url, headers=UA, stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    fh.write(chunk)
        tmp.replace(out)
    return out


def pixabay_video(vid, key, min_height=1080):
    """Download the largest rendition (4K when available, never below 1080p) and record the credit."""
    hits = _pb_api("videos/", id=str(vid))["hits"]
    if not hits:
        raise ValueError(f"pixabay video {vid} not found")
    h = hits[0]
    sizes = [v for v in h["videos"].values() if v.get("url")]
    best = max(sizes, key=lambda v: v["width"] * v["height"])
    if min(best["width"], best["height"]) < min_height:
        raise ValueError(f"pixabay video {vid} below {min_height}p ({best['width']}x{best['height']})")
    PB_DIR.mkdir(exist_ok=True)
    out = _pb_download(best["url"], PB_DIR / f"v_{vid}_{best['width']}x{best['height']}.mp4")
    _pb_record(key, h, "video")
    return out


def pixabay_image(pid, key):
    """Download the largest image the API serves (largeImageURL, max 1280px edge) and record the credit."""
    hits = _pb_api("", id=str(pid))["hits"]
    if not hits:
        raise ValueError(f"pixabay image {pid} not found")
    h = hits[0]
    if h.get("isAiGenerated"):
        raise ValueError(f"pixabay image {pid} is AI-generated")
    url = h.get("imageURL") or h.get("fullHDURL") or h["largeImageURL"]
    PB_DIR.mkdir(exist_ok=True)
    out = _pb_download(url, PB_DIR / f"i_{pid}.jpg")
    _pb_record(key, h, "image")
    return out


def commons_video(title, key, max_mb=80):
    """Commons video (license-checked). Downloads only the first `max_mb` MB of the original in one ranged
    request (enough for the segments used) and caches it. Returns (path, info)."""
    info = commons_asset(title, key)
    record(key, **{**load_credits()[key], "kind": "video"})
    out = CACHE / f"cmv_{hashlib.md5(title.encode()).hexdigest()[:10]}.webm"
    if not out.exists():
        r = _get(info["url"], headers={"Range": f"bytes=0-{max_mb * 2**20 - 1}"})
        out.write_bytes(r.content)
    return out, info
