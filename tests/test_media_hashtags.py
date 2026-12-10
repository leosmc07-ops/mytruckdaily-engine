import sys
import types

import pytest

from engine import media_pick, writer


@pytest.mark.parametrize("raw", [
    "#trucking #freight #cdl #fmcsa #brokers #safety",
    ["#Trucking", "#Freight", "#CDL", "#FMCSA", "#Brokers", "#Safety"],
    ["trucking", "freight", "cdl", "fmcsa", "brokers", "safety"],
    ["#trucking #freight #cdl #fmcsa #brokers #safety"],
    "trucking, freight, cdl, fmcsa, brokers, safety",
])
def test_hashtags_any_shape(raw):
    errs = []
    out = writer._hashtags(raw, errs)
    assert errs == [] and out == "#trucking #freight #cdl #fmcsa #brokers #safety"


def test_hashtags_never_reject_and_fill_defaults():
    errs = []
    out = writer._hashtags("#18wheeler", errs)
    assert errs == [] and out.split() == writer.DEFAULT_TAGS
    assert writer._hashtags(None, errs).split() == writer.DEFAULT_TAGS


def test_truck_query():
    assert media_pick.truck_query("warehouse workers") == "warehouse workers truck"
    assert media_pick.truck_query("semi truck highway") == "semi truck highway"
    assert media_pick.truck_query("lorry motorway") == "lorry motorway"


def _video(i, tags, dur=20, w=1920, h=1080):
    return {"id": i, "tags": tags, "duration": dur, "videos": {"large": {"url": f"https://v/{i}", "width": w, "height": h}}}


def test_clips_must_be_tagged_as_trucks(monkeypatch):
    hits = [_video(1, "rain, window, glass, drops"), _video(2, "port, container, ship, aerial"),
            _video(3, "truck, highway, road"), _video(4, "forest, trees, aerial"), _video(5, "semi, trailer, freeway"),
            _video(6, "lorry, motorway"), _video(7, "truck, short", dur=5), _video(8, "trucks, convoy", w=1280, h=720),
            _video(9, "tractor-trailer, interstate"), _video(10, "truck driver, cab"), _video(11, "big rig, sunset")]
    fake = types.SimpleNamespace(pixabay_search_videos=lambda q, **kw: hits)
    monkeypatch.setitem(sys.modules, "media", fake)
    clips = media_pick.pick_clips(["warehouse"], [{"commons": "File:x.webm", "start": 0}], set())
    ids = [c["pixabay"] for c in clips]
    assert len(ids) == 5 and set(ids) <= {3, 5, 6, 9, 10, 11}
    assert all(c["backup"]["commons"] == "File:x.webm" for c in clips)


def test_photos_need_transport_tags(monkeypatch):
    hits = [{"id": 1, "tags": "cat, pet"}, {"id": 2, "tags": "truck, road"}, {"id": 3, "tags": "flowers"},
            {"id": 4, "tags": "warehouse, logistics"}]
    fake = types.SimpleNamespace(pixabay_search_images=lambda q, **kw: hits, openverse_search=lambda q, **kw: [])
    monkeypatch.setitem(sys.modules, "media", fake)
    photos = media_pick.pick_photos(["x"], 2, set())
    assert [p["pixabay"] for p in photos] == [2, 4]


REAL_TAGS = {   # actual Pixabay tags (Dec 2026)
    107330: "Oregon, semi-truck, truck, white trailer, highway, interstate, aerial, drone, transportation, freight, road",
    90727: "articulated truck, lorry, semi-trailer, supermarket delivery, freight transport, logistics, highway, road",
    37377: "highway, truck, semi-truck, freight, transportation, traffic, vehicle, driving, road, asphalt, lane, "
           "road-marking, guardrail, median",
    29021: "shipping container, container yard, port, cargo, freight, logistics, container handler, crane, gantry crane, "
           "transport, shipping, dock, import, export, industry, maritime, vehicle, truck",
    141045: "shipping container, container terminal, port, cargo, freight, logistics, straddle carrier, gantry crane, "
            "cargo ship, container yard, harbor, transportation, supply chain, truck",
    8359: "driving, rain, highway, truck, dashcam, windshield-wiper, wet-road, traffic, freight-truck",
    282082: "tractor, farmer, urban, highway, transport, driving, road, transportation, truck, fuel truck, semi-truck",
    3572: "road, railway track, traffic, car, truck, vehicle, transport, railroad, highway",
    103452: "traffic, highway, aerial-view, top-down, vehicle, car, truck, semi-truck, van, road, freeway",
}


def test_clip_rank_on_real_pixabay_tags():
    ok = {i for i, t in REAL_TAGS.items() if media_pick.clip_rank(t) is not None}
    assert ok == {107330, 90727, 37377}
    assert media_pick.clip_rank(REAL_TAGS[90727]) == 0 < media_pick.clip_rank(REAL_TAGS[37377])


def test_clips_reuse_least_recently_used(monkeypatch):
    hits = [_video(i, "truck, highway", dur=40) for i in range(1, 8)]
    fake = types.SimpleNamespace(pixabay_search_videos=lambda q, **kw: hits)
    monkeypatch.setitem(sys.modules, "media", fake)
    recent = [f"pixabay:{i}" for i in (5, 2, 7, 1, 3)]          # oldest first; 4 and 6 are fresh
    clips = media_pick.pick_clips(["x"], [{"commons": "File:x.webm"}], set(recent), recent=recent)
    assert [c["pixabay"] for c in clips] == [4, 6, 5, 2, 7]
    fresh, reused = clips[0], clips[2]
    assert fresh["start"] == 2.0 and reused["start"] > fresh["start"]      # reused clips start later in the footage
    assert reused["start"] + media_pick.SEG <= 40


def test_clips_fail_only_when_pool_is_too_small(monkeypatch):
    hits = [_video(i, "truck, highway") for i in range(1, 5)]
    monkeypatch.setitem(sys.modules, "media", types.SimpleNamespace(pixabay_search_videos=lambda q, **kw: hits))
    with pytest.raises(RuntimeError, match="4 of 5"):
        media_pick.pick_clips(["x"], [{"commons": "File:x.webm"}], {"pixabay:1"}, recent=["pixabay:1"])


def test_reel_fit_defaults_to_the_approved_crop():
    import make_reel
    assert make_reel.FIT == "crop"
