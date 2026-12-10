from engine import factcheck as fc

SOURCE = ("Refrigerated carriers rejected 23.4% of contract loads this week, up from 11.2% a year ago. "
          "Van spot rates averaged $3.59 a mile. About 178,500 crashes were recorded, three agencies said, "
          "and fatal crashes fell 25% since 2022.")


def test_figures_in_source_pass():
    assert fc.unsupported(["Reefer rejections hit 23.4%", "Spot rates: $3.59/mile", "-25%", "178,500 crashes"],
                          SOURCE) == []


def test_figures_not_in_source_fail():
    bad = fc.unsupported(["Rejections near 23%", "about 1 in 4 loads", "since 2021"], SOURCE)
    assert "23" in bad and "1" in bad and "4" in bad and "2021" in bad


def test_rounding_and_unit_changes_are_rejected():
    assert fc.unsupported(["178.5K crashes"], SOURCE) == ["178.5"]
    assert fc.unsupported(["$3.60 a mile"], SOURCE) == ["3.6"]


def test_spelled_out_numbers():
    assert fc.unsupported(["three agencies"], SOURCE) == []                 # source has "three"
    assert "23" in fc.unsupported(["twenty-three percent"], SOURCE)
    assert "doubled" in fc.unsupported(["rejections doubled"], SOURCE)
    assert "million" in fc.unsupported(["a million loads"], SOURCE)


def test_no_source_means_no_figures_at_all():
    assert fc.unsupported(["Check the rate con line by line"], None) == []
    assert fc.unsupported(["Keep 3 months of cash"], None) == ["3"]
    assert fc.unsupported(["Keep two months of cash"], None) == ["2"]
    assert fc.unsupported(["Keep hundreds aside"], None) == ["hundreds"]


def test_interstate_numbers_count_as_figures():
    assert fc.unsupported(["Crash on I-40"], SOURCE) == ["40"]


def test_copied_phrases():
    src = "The agency said the new rule will require brokers to disclose the full rate paid by the shipper on every load."
    assert fc.copied_phrases(["Brokers will soon have to show carriers what the shipper paid."], src) == []
    hits = fc.copied_phrases(["Now the new rule will require brokers to disclose the full rate paid by shippers."], src)
    assert hits


def test_text_fields_skip_media_and_meta():
    content = {"cover_headline": "A 23% jump", "source_url": "https://x.com/2024/9", "cover_photo": {"pixabay": 123},
               "slides": [{"stat": "23%", "photo": {"pixabay": 999}}]}
    assert sorted(fc.text_fields(content)) == ["23%", "A 23% jump"]


def test_prompts_forbid_estimates_and_require_word_for_word_figures():
    from engine import writer
    assert "word-for-word" in writer.SYSTEM and "NEVER ESTIMATE" in writer.SYSTEM
    for spec in (writer.REEL_SPEC, writer.NEWS_SPEC):
        assert "word-for-word" in spec and "thousands" in spec
