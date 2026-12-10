import make_reel


def _words(spec):
    """spec: list of (word, pause_before_seconds); each word lasts 0.3 s."""
    out, t = [], 0.1
    for w, pause in spec:
        t += pause
        out.append({"w": w, "s": t, "d": 0.3})
        t += 0.3
    return out


def test_split_points_cut_at_sentence_pauses():
    segs = ["The agency, today, said no.", "Carriers lose.", "Follow My Truck Daily for more."]
    words = _words([("The", 0), ("agency", .05), ("today", .25), ("said", .2), ("no", .05),
                    ("Carriers", .45), ("lose", .05),
                    ("Follow", .5), ("My", .05), ("Truck", .05), ("Daily", .05), ("for", .05), ("more", .05)])
    assert make_reel.split_points(words, segs) == [5, 7]


def test_split_points_tolerate_word_count_mismatch():
    segs = ["Eighty-six percent agree.", "Follow My Truck Daily."]        # TTS may report 'Eighty-six' as one word
    words = _words([("Eighty-six", 0), ("percent", .05), ("agree", .05), ("Follow", .5), ("My", .05),
                    ("Truck", .05), ("Daily", .05)])
    assert make_reel.split_points(words, segs) == [3]


def test_single_segment_has_no_cuts():
    assert make_reel.split_points(_words([("One", 0), ("two", .05)]), ["One two."]) == []


def test_tts_is_one_request_with_short_retries(monkeypatch, tmp_path):
    calls = []

    def fake_tts(text, rate, out, tries=3):
        calls.append(text)
        return [{"w": "First", "s": 0.1, "d": 0.3}, {"w": "one", "s": 0.45, "d": 0.3},
                {"w": "Second", "s": 1.2, "d": 0.3}, {"w": "one", "s": 1.55, "d": 0.3}]

    monkeypatch.setattr(make_reel, "tts_retry", fake_tts)
    monkeypatch.setattr(make_reel, "_decode", lambda p: __import__("numpy").zeros(24000, "float32"))
    monkeypatch.setattr(make_reel, "TMP", tmp_path)
    make_reel.build_voice(["First one.", "Second one."], "+4%")
    assert calls == ["First one. Second one."]
    assert make_reel.TTS_WAIT == (8, 15)
