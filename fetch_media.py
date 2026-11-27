"""Fetch the remaining Commons assets slowly (Wikimedia asks for ~10 min between bulk requests)."""
import time, sys, media
from make_news import load_photo
from common import CONTENT

PAUSE = 660
jobs = [
    ("video", "File:Drone video of South of the Border - World Famous Roadside Attraction.webm", 60),
    ("video", "File:OR58 Truck Recovery drone video.webm", 40),
    ("photo", CONTENT["diesel"]["cover_photo"], "diesel:cover"),
    ("photo", CONTENT["diesel"]["takeaway_photo"], "diesel:takeaway"),
]
first = True
for kind, spec, extra in jobs:
    if not first:
        print(f"pausing {PAUSE}s", flush=True)
        time.sleep(PAUSE)
    first = False
    if kind == "video":
        p, info = media.commons_video(spec, "reel:" + spec, max_mb=extra)
        print("video ok", p.name, p.stat().st_size // 2**20, "MB", flush=True)
    else:
        ph = load_photo(spec, extra)
        print("photo ok", ph["path"].name, ph["credit"], flush=True)
print("ALL FETCHED")
