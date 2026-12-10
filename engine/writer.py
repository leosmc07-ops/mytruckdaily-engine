"""Gemini writes each post in original words; every draft goes through the checks below before it's rendered.

Per draft: JSON shape + length limits, number check (every figure must be in the source; tips may have none),
originality check (no long phrase copied from the source). A rejected draft is sent back with the exact reasons,
up to SCRIPT_TRIES times per story / topic; after that the story is given up and the next one is tried.
"""
import json
import re
from typing import Callable, List, Optional, Tuple

from engine import factcheck
from engine.config import log
from engine.feeds import Story
from engine.llm import Gemini, LLMError

SCRIPT_TRIES = 3

SYSTEM = """You write for My Truck Daily (@mytruckdaily), an Instagram account with US freight and trucking news for \
truck drivers, owner-operators, dispatchers and small-fleet owners.
Rules:
- Write everything in your own words. Never copy a sentence or a long phrase from the article.
- Plain, direct American English. Short sentences. No hype, no emojis, no exclamation marks, no clickbait.
- Use only facts that are in the article. Never invent quotes, names, dates or numbers.
- FIGURES: only use a number that appears word-for-word in the article, written the same way the article writes \
it (same digits, decimals and units). Do not round, convert, add, subtract or compute anything. No years, dates, \
counts, ordinals or interstate numbers unless the article has that exact number.
- NEVER ESTIMATE: no vague or approximate quantities that are not word-for-word in the article: no "thousands", \
"hundreds", "millions", "billions", "dozens", "tens of thousands", "a handful", and no "nearly", "roughly", \
"about", "more than", "over" or "up to" in front of a number. If the article gives no exact figure, describe it \
without a number (e.g. "many carriers", "a large share"). If unsure, leave the number out.
- Return one JSON object only, matching the requested fields exactly."""

TIP_SYSTEM = """You write practical dispatch and business tips for My Truck Daily (@mytruckdaily), an Instagram \
account for US truck drivers, owner-operators, dispatchers and small-fleet owners.
Rules:
- Specific, useful, experienced advice in plain American English. Short sentences. No hype, no emojis, no \
exclamation marks.
- NO NUMBERS AT ALL: no digits, no spelled-out numbers (one, two, ten, hundred...), no percentages, no dollar \
amounts, no "double"/"half"/"twice". These tips have no source to check figures against.
- No legal or tax advice beyond general good practice; suggest checking with a professional where it matters.
- Return one JSON object only, matching the requested fields exactly."""

NEWS_SPEC = """Write an Instagram news carousel about the article below.
Keep every field SHORT: these are slides read on a phone. Word counts are targets; character limits are hard
limits (a longer field is rejected).
JSON fields:
{
 "kicker": "topic label, 1-2 words, CAPITALS, max 20 characters (e.g. RATES, SAFETY, REGULATION, CAPACITY, FUEL, FRAUD)",
 "cover_headline": "about 8 words (max 64 characters), the news in plain words",
 "cover_sub": "about 15 words (max 130 characters), one sentence of context",
 "highlight": "one single word copied from cover_headline to show in amber",
 "slides": [
   {"kicker": "2-3 words, CAPITALS, max 20 characters (e.g. THE NUMBERS, THE CATCH, WHY IT MATTERS)",
    "stat": "max 10 characters: one figure copied exactly from the article, e.g. 23%, $3.59, 1,200",
    "stat_label": "about 8 words (max 80 characters): what that figure measures",
    "body": "about 20 words (max 170 characters): one or two short sentences explaining it"},
   {"kicker": "...", "stat": "a different figure from the article", "stat_label": "...", "body": "..."}
 ],
 "take": {"points": [
   {"title": "about 4 words (max 34 characters)", "body": "about 18 words (max 140 characters)"},
   {"title": "...", "body": "..."},
   {"title": "...", "body": "..."}]},
 "cta_title": "about 5 words (max 48 characters), a short sign-off line that fits the story",
 "caption_title": "about 10 words (max 100 characters)",
 "caption_body": "about 90 words (max 800 characters), 2-3 short paragraphs separated by a blank line; the last \
paragraph starts with 'What this means for drivers:'",
 "hashtags": "6 to 8 lowercase hashtags in one string separated by spaces, e.g. \"#trucking #freight\", no digits",
 "photo_queries": ["3 short stock-photo searches that fit the story, e.g. 'semi truck highway', 'truck stop night'"]
}
"take" = WHAT THIS MEANS FOR DRIVERS: three concrete, practical consequences for drivers / owner-operators.
NUMBERS: every slide, take point and the caption may only use numbers that appear word-for-word in the article. No estimates or vague quantities (thousands, hundreds, millions, dozens, nearly, about...)."""

REEL_SPEC = """Write a 30-second Instagram Reel voiceover script about the article below.
JSON fields:
{
 "kicker": "topic label, 1-2 words, CAPITALS, max 20 characters",
 "headline": "about 8 words (max 70 characters), shown on screen under the kicker",
 "voiceover": ["3 or 4 spoken segments, 48 to 60 words in total. Hook first, then the key facts, then one \
sentence on what it means for drivers. Don't end with a call to follow (it is added automatically)."],
 "caption_title": "about 10 words (max 100 characters)",
 "caption_body": "about 90 words (max 800 characters), 2 short paragraphs separated by a blank line; the last \
starts with 'What this means for drivers:'",
 "hashtags": "6 to 8 lowercase hashtags in one string separated by spaces, e.g. \"#trucking #freight\", no digits",
 "clip_queries": ["4 short stock-video searches that each include the word truck, e.g. 'semi truck highway', 'truck loading dock'"]
}
NUMBERS: the voiceover, headline and caption may only use numbers that appear word-for-word in the article. No estimates or vague quantities (thousands, hundreds, millions, dozens, nearly, about...)."""

TIP_SPEC = """Write a {category} tip carousel on this topic: {topic}
JSON fields:
{{
 "kicker": "{kicker}",
 "cover_headline": "about 8 words (max 64 characters), the tip as a promise or a warning",
 "cover_sub": "about 15 words (max 130 characters), one sentence on why it matters",
 "highlight": "one single word copied from cover_headline to show in amber",
 "points": [
   {{"title": "about 6 words (max 60 characters), an action", "body": "about 25 words (max 200 characters), how to do it and why"}},
   {{"title": "...", "body": "..."}},
   {{"title": "...", "body": "..."}}],
 "cta_title": "about 5 words (max 48 characters), a short sign-off line",
 "caption_title": "about 10 words (max 100 characters)",
 "caption_body": "about 90 words (max 800 characters), 2-3 short paragraphs separated by a blank line",
 "hashtags": "6 to 8 lowercase hashtags in one string separated by spaces, e.g. \"#trucking #freight\", no digits",
 "photo_queries": ["3 short stock-photo searches that fit, e.g. 'truck dispatcher office', 'semi truck loading dock'"]
}}"""


class WriteError(RuntimeError):
    pass


# ---------------------------------------------------------------------- validation helpers
def _s(obj, key, maxlen, errors, minlen=2, where=""):
    v = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(v, str) or len(v.strip()) < minlen:
        errors.append(f"{where}{key} is missing")
        return ""
    v = v.strip()
    if len(v) > maxlen:
        errors.append(f"{where}{key} is {len(v)} chars (max {maxlen})")
    return v


DEFAULT_TAGS = ["#trucking", "#freight", "#truckers", "#owneroperator", "#logistics", "#truckdriver"]


def _hashtags(v, errors) -> str:
    """Hashtags in any shape (string, list, with or without #, commas) -> '#a #b ...'. Never rejects a draft:
    words with digits are dropped and the defaults fill up to 6."""
    raw = " ".join(x for x in v if isinstance(x, str)) if isinstance(v, list) else (v if isinstance(v, str) else "")
    words = re.split(r"[\s,;]+", raw.lower())
    tags = ["#" + re.sub(r"[^a-z_]", "", w.lstrip("#")) for w in words if w.strip("#") and not re.search(r"\d", w)]
    tags = [t for t in dict.fromkeys(tags) if len(t) > 2]
    for d in DEFAULT_TAGS:
        if len(tags) >= 6:
            break
        if d not in tags:
            tags.append(d)
    return " ".join(tags[:8])


def _queries(v, default: List[str]) -> List[str]:
    q = [x.strip() for x in (v or []) if isinstance(x, str) and 2 < len(x.strip()) < 60] if isinstance(v, list) else []
    return q[:4] or default


def _highlight(d, headline_key, errors) -> List[str]:
    w = (d.get("highlight") or "").strip().strip(".,!?:;").lower()
    words = re.findall(r"[a-z0-9$%'.-]+", d.get(headline_key, "").lower())
    return [w] if w and w in [x.strip(".") for x in words] else []


def _caption_body(v, maxlen, errors, needs_take=True) -> str:
    body = _s({"caption_body": v}, "caption_body", maxlen, errors, minlen=40)
    if needs_take and body and "what this means for drivers" not in body.lower():
        errors.append("caption_body must have a paragraph starting 'What this means for drivers:'")
    return body


def validate_news(d: dict) -> Tuple[dict, List[str]]:
    e: List[str] = []
    out = {"kicker": _s(d, "kicker", 20, e).upper(), "cover_headline": _s(d, "cover_headline", 64, e),
           "cover_sub": _s(d, "cover_sub", 130, e)}
    slides = d.get("slides") if isinstance(d.get("slides"), list) else []
    if len(slides) < 2:
        e.append("slides: need exactly 2 stat slides")
    out["slides"] = []
    for i, sl in enumerate(slides[:2]):
        w = f"slides[{i}]."
        stat = _s(sl, "stat", 10, e, minlen=1, where=w)
        if stat and not re.search(r"\d", stat):
            e.append(f"{w}stat must be a figure from the article")
        out["slides"].append({"kicker": _s(sl, "kicker", 20, e, where=w).upper(), "stat": stat,
                              "stat_label": _s(sl, "stat_label", 80, e, where=w), "body": _s(sl, "body", 170, e, where=w)})
    if len(out["slides"]) == 2 and out["slides"][0]["stat"] == out["slides"][1]["stat"]:
        e.append("slides: the two stats must be different figures")
    pts = (d.get("take") or {}).get("points") if isinstance(d.get("take"), dict) else None
    if not isinstance(pts, list) or len(pts) < 3:
        e.append("take.points: need exactly 3 points")
        pts = []
    out["take"] = {"label": "WHAT THIS MEANS", "title": "For drivers",
                   "points": [{"title": _s(p, "title", 34, e, where=f"take.points[{i}]."),
                               "body": _s(p, "body", 140, e, where=f"take.points[{i}].")} for i, p in enumerate(pts[:3])]}
    out["cta_title"] = _s(d, "cta_title", 48, e)
    out["caption_title"] = _s(d, "caption_title", 100, e)
    out["caption_body"] = _caption_body(d.get("caption_body"), 800, e)
    out["hashtags"] = _hashtags(d.get("hashtags"), e)
    out["highlight"] = _highlight({**d, "cover_headline": out["cover_headline"]}, "cover_headline", e)
    out["photo_queries"] = _queries(d.get("photo_queries"), [])
    return out, e


def validate_reel(d: dict) -> Tuple[dict, List[str]]:
    e: List[str] = []
    vo = d.get("voiceover")
    vo = [vo] if isinstance(vo, str) else vo if isinstance(vo, list) else []
    vo = [v.strip() for v in vo if isinstance(v, str) and v.strip()]
    n = sum(len(v.split()) for v in vo)
    if not vo:
        e.append("voiceover is missing")
    elif not 40 <= n <= 62:
        e.append(f"voiceover is {n} words (need 48 to 60)")
    if any("follow" in v.lower() for v in vo):
        e.append("voiceover must not ask people to follow (added automatically)")
    out = {"kicker": _s(d, "kicker", 20, e).upper(), "headline": _s(d, "headline", 70, e), "voiceover": vo[:4],
           "caption_title": _s(d, "caption_title", 100, e),
           "caption_body": _caption_body(d.get("caption_body"), 800, e),
           "hashtags": _hashtags(d.get("hashtags"), e), "clip_queries": _queries(d.get("clip_queries"), [])}
    return out, e


def validate_tip(d: dict) -> Tuple[dict, List[str]]:
    e: List[str] = []
    out = {"kicker": "", "cover_headline": _s(d, "cover_headline", 64, e),          # kicker is set by write_tip
           "cover_sub": _s(d, "cover_sub", 130, e)}
    pts = d.get("points") if isinstance(d.get("points"), list) else []
    if len(pts) < 3:
        e.append("points: need exactly 3 points")
    out["points"] = [{"title": _s(p, "title", 60, e, where=f"points[{i}]."),
                      "body": _s(p, "body", 200, e, where=f"points[{i}].")} for i, p in enumerate(pts[:3])]
    out["cta_title"] = _s(d, "cta_title", 48, e)
    out["caption_title"] = _s(d, "caption_title", 100, e)
    out["caption_body"] = _caption_body(d.get("caption_body"), 800, e, needs_take=False)
    out["hashtags"] = _hashtags(d.get("hashtags"), e)
    out["highlight"] = _highlight({**d, "cover_headline": out["cover_headline"]}, "cover_headline", e)
    out["photo_queries"] = _queries(d.get("photo_queries"), [])
    return out, e


# ---------------------------------------------------------------------- the loop
def _draft(llm: Gemini, system: str, prompt: str, validate: Callable, source: Optional[str], label: str):
    """Up to SCRIPT_TRIES drafts; each rejection is fed back to the model. Returns (content, model, tries)."""
    feedback = ""
    problems: List[str] = []
    for attempt in range(1, SCRIPT_TRIES + 1):
        try:
            raw, model = llm.generate(system, prompt + feedback)
        except LLMError as ex:
            raise WriteError(str(ex)) from ex
        if not isinstance(raw, dict):
            problems = ["the reply was not a JSON object"]
        else:
            content, problems = validate(raw)
            texts = factcheck.text_fields(content)
            bad = factcheck.unsupported(texts, source)
            if bad:
                problems.append("these figures are not in the article: " + ", ".join(bad[:12]) +
                                ("; remove them or describe it without a number (no estimates like thousands or hundreds)"
                                 if source else " (tips must contain no numbers at all)"))
            copied = factcheck.copied_phrases(texts, source)
            if copied:
                problems.append("these phrases are copied from the article, rewrite them in your own words: " +
                                "; ".join(f'"{c}"' for c in copied[:4]))
            if not problems:
                log(f"   {label}: draft {attempt} passed checks ({model})")
                return content, model, attempt
        log(f"   {label}: draft {attempt} rejected: {'; '.join(problems)[:400]}")
        feedback = ("\n\nYOUR PREVIOUS DRAFT WAS REJECTED for these reasons:\n- " + "\n- ".join(problems) +
                    "\nFix exactly these problems and return the complete JSON again.")
    raise WriteError(f"{label}: rejected {SCRIPT_TRIES} drafts; last problems: {'; '.join(problems)[:500]}")


def _article(story: Story) -> str:
    return (f"ARTICLE ({story.source}, published {story.published:%Y-%m-%d})\nTITLE: {story.title}\nURL: {story.url}\n\n"
            f"{story.text}")


def source_text(story: Story) -> str:
    return f"{story.title}\n{story.text}"


def write_news(llm: Gemini, story: Story):
    return _draft(llm, SYSTEM, NEWS_SPEC + "\n\n" + _article(story), validate_news, source_text(story), "news carousel")


def write_reel(llm: Gemini, story: Story):
    return _draft(llm, SYSTEM, REEL_SPEC + "\n\n" + _article(story), validate_reel, source_text(story), "reel script")


def write_tip(llm: Gemini, topic: dict):
    kicker = "DISPATCH TIP" if topic["category"] == "dispatch" else "BUSINESS TIP"
    prompt = TIP_SPEC.format(category=topic["category"], topic=topic["topic"], kicker=kicker)
    content, model, tries = _draft(llm, TIP_SYSTEM, prompt, validate_tip, None, "tip carousel")
    content["kicker"] = kicker
    return content, model, tries


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)
