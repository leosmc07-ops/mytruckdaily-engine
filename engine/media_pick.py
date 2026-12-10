"""Pick photos and clips for a post automatically, using the license-checked sources in media.py.

Photos: Pixabay (primary; not AI-generated), Openverse CC0/PD as backup. Clips: Pixabay videos (>= 1080p, long enough
for a reel segment); each clip carries a Commons backup from content.json. Anything used in the last RECENT posts'
worth of media is skipped so posts don't repeat the same pictures.
"""
import re
from typing import List

from engine.config import log

DEFAULT_PHOTO_QUERIES = ["semi truck highway", "truck driver", "freight truck", "truck stop", "tractor trailer road"]
DEFAULT_CLIP_QUERIES = ["semi truck highway", "semi truck driving", "truck convoy highway", "lorry motorway",
                        "tractor trailer road", "truck aerial highway"]
# a reel clip must be tagged as a truck on Pixabay; photos may also be broader transport scenes
CLIP_TAGS = re.compile(r"\b(trucks?|lorry|lorries|semi|semitrailer|trailer|tractor[- ]trailer|eighteen[- ]wheeler|"
                       r"big rig|freight truck|truck driver|trucking)\b", re.I)
PHOTO_TAGS = re.compile(r"\b(trucks?|lorry|lorries|semi|trailer|freight|cargo|logistics|warehouse|highway|motorway|"
                        r"road|interstate|diesel|fuel|driver|transport|shipping|delivery|dock|container)\b", re.I)


CLIP_BLOCK = re.compile(r"\b(ports?|harbou?rs?|container (yard|terminal|ship)s?|ships?|cargo ship|vessels?|maritime|"
                        r"cranes?|gantry|rail|railway|railroad|trains?|airplanes?|aircraft|airport|boats?|farms?|"
                        r"farmer|tractor(?![- ]?trailer)|rain|rainy|windshield|wipers?|toys?|lego|models?|cartoon|"
                        r"animation|3d|render(ing)?|"
                        # trucks that aren't over-the-road freight
                        r"military|army|unimog|mining|mine|quarry|dump truck|tipper|fire ?truck|fire engine|garbage|"
                        r"refuse|pickup|pick-up|monster truck|food truck|ice cream|tow truck|off-road|offroad|"
                        r"construction|excavator|bulldozer|concrete mixer|cement|garage|workshop|repair|municipal|"
                        r"snow ?plow|winter service)\b", re.I)
CLIP_TOP = 4          # a truck tag must be among a clip's first CLIP_TOP tags (Pixabay lists the main subject first)


def clip_rank(tags: str):
    """Position of the first truck tag (lower = more about trucks), or None when the clip is off-topic: no truck
    tag in the first CLIP_TOP tags, or a blocked subject (ports, ships, rail, farm tractors, rain on glass...)
    in its first 12 tags. Pixabay tags port footage 'truck' too, just far down the list."""
    tl = [t.strip() for t in tags.split(",") if t.strip()]
    if any(CLIP_BLOCK.search(t) for t in tl[:12]):
        return None
    idx = next((i for i, t in enumerate(tl) if CLIP_TAGS.search(t)), None)
    return idx if idx is not None and idx < CLIP_TOP else None


def truck_query(q: str) -> str:
    """Searches for clips always include a truck word (Gemini's 'warehouse workers' -> 'warehouse workers truck')."""
    return q if CLIP_TAGS.search(q) else f"{q} truck"


RECENT = 400
CLIPS_PER_QUERY = 2  # spread a reel's clips across searches
SEG = (30.0 + 4 * 0.5) / 5          # make_reel segment length (DUR, NSEG, XF)


def _media():
    import media  # repo-root module (imports common -> content.json defaults; fine in the engine process)
    return media


def pick_photos(queries: List[str], n: int, avoid: set) -> List[dict]:
    """n photo specs for make_news / make_tip / make_diesel: {"pixabay": id} or {"openverse": id}."""
    m = _media()
    picked, seen = [], set(avoid)
    for q in list(dict.fromkeys((queries or []) + DEFAULT_PHOTO_QUERIES)):
        for orientation in ("vertical", "all"):
            try:
                hits = m.pixabay_search_images(q, per_page=40, min_width=1200, orientation=orientation)
            except Exception as e:  # noqa: BLE001
                log(f"   pixabay photo search failed for {q!r}: {str(e)[:120]}")
                hits = []
            for h in hits:
                key = f"pixabay:{h['id']}"
                if key in seen or not PHOTO_TAGS.search(h.get("tags", "")):
                    continue
                seen.add(key)
                picked.append({"pixabay": h["id"], "fx": 0.5, "fy": 0.45})
                if len(picked) >= n:
                    return picked
                break                       # one per query/orientation: spread the look across searches
    for q in list(dict.fromkeys((queries or []) + DEFAULT_PHOTO_QUERIES)):
        try:
            hits = m.openverse_search(q, page_size=20, license="cc0,pdm")
        except Exception as e:  # noqa: BLE001
            log(f"   openverse search failed for {q!r}: {str(e)[:120]}")
            continue
        for h in hits:
            key = f"openverse:{h['id']}"
            if key in seen or (h.get("width") or 0) < 1200:
                continue
            seen.add(key)
            picked.append({"openverse": h["id"], "fx": 0.5, "fy": 0.45})
            if len(picked) >= n:
                return picked
    if len(picked) < n:
        raise RuntimeError(f"found only {len(picked)} of {n} usable photos")
    return picked


def pick_clips(queries: List[str], backups: List[dict], avoid: set, n: int = 5, recent: List[str] = ()) -> List[dict]:
    """n clip specs for make_reel: {"pixabay": id, "start": s, "fx": 0.5, "backup": {...Commons...}}.

    Fresh clips first (at most CLIPS_PER_QUERY per search, then the rest), spread across the story's searches and
    DEFAULT_CLIP_QUERIES. Pixabay has only a few dozen clips that pass clip_rank, so when there aren't n fresh
    ones the least recently used clips are reused (oldest in `recent` first), starting later in the footage."""
    m = _media()
    order = {k: i for i, k in enumerate(recent)}
    first, rest, used, seen = [], [], [], set()
    for q in list(dict.fromkeys([truck_query(x) for x in (queries or [])] + DEFAULT_CLIP_QUERIES)):
        try:
            hits = m.pixabay_search_videos(q, per_page=100, min_width=1920)
        except Exception as e:  # noqa: BLE001
            log(f"   pixabay video search failed for {q!r}: {str(e)[:120]}")
            continue
        taken = 0
        ranked = sorted((r, i, h) for i, h in enumerate(hits) if (r := clip_rank(h.get("tags", ""))) is not None)
        for _, _, h in ranked:
            key = f"pixabay:{h['id']}"
            dur = float(h.get("duration") or 0)
            best = max((v for v in h.get("videos", {}).values() if v.get("url")),
                       key=lambda v: v.get("width", 0) * v.get("height", 0), default=None)
            if key in seen or dur < SEG + 1.5 or not best or min(best["width"], best["height"]) < 1080:
                continue
            seen.add(key)
            if key in avoid:
                used.append((order.get(key, len(order)), h["id"], dur))
            elif taken < CLIPS_PER_QUERY:
                first.append((h["id"], dur))
                taken += 1
            else:
                rest.append((h["id"], dur))
    fresh = [(i, d, False) for i, d in first + rest]
    reuse = [(i, d, True) for _, i, d in sorted(used)]          # least recently used first
    chosen = (fresh + reuse)[:n]
    if len(chosen) < n:
        raise RuntimeError(f"found only {len(chosen)} of {n} usable clips")
    if any(r for _, _, r in chosen):
        log(f"   only {len(fresh)} fresh clip(s): reusing {sum(r for _, _, r in chosen)} least recently used")
    picked = []
    for vid, dur, reused in chosen:
        room = max(dur - SEG - 0.5, 0.0)
        start = room * 0.6 if reused and room > SEG else min(2.0, room / 2)    # reused: a later part of the clip
        picked.append({"pixabay": vid, "start": round(start, 1), "fx": 0.5, "backup": backups[len(picked) % len(backups)]})
    return picked


def media_keys(specs: List[dict]) -> List[str]:
    out = []
    for sp in specs:
        if sp.get("pixabay"):
            out.append(f"pixabay:{sp['pixabay']}")
        elif sp.get("openverse"):
            out.append(f"openverse:{sp['openverse']}")
    return out
