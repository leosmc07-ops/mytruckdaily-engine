"""Number check + originality check for generated copy.

Number check: every figure in the generated text (digits, and spelled-out numbers like "twenty-three") must appear
in the source article. Values are compared, not strings: "$3.59", "3.59/mile" and "3.59" all match a source "3.59",
"178,500" matches "178,500" but not "178.5". The sign is ignored (a source "fell 10.5%" allows "-10.5%"). With no
source (tips), no figure is allowed at all.

Originality check: no run of COPY_WORDS consecutive words may be copied from the source.
"""
import re
from typing import Iterable, List, Optional, Set

COPY_WORDS = 10

_NUM = re.compile(r"(?<![A-Za-z])[-+−]?\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
_UNITS = {"zero": 0, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_BIG = {"hundred": 100, "thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9, "trillion": 10 ** 12}
_WORDNUM = re.compile(r"\b(" + "|".join(sorted(list(_UNITS) + list(_TENS), key=len, reverse=True)) +
                      r")(?:[- ](" + "|".join(k for k in _UNITS if _UNITS[k] < 10 and k != "zero") + r"))?\b", re.I)
_BIGWORD = re.compile(r"\b(hundreds?|thousands?|millions?|billions?|trillions?|dozens?|half|double[ds]?|"
                      r"triple[ds]?|quadruple[ds]?|twice)\b", re.I)


def _canon(intpart: str, frac: Optional[str]) -> str:
    v = float(intpart.replace(",", "") + (frac or ""))
    return f"{v:.6f}".rstrip("0").rstrip(".")


def figures(text: str) -> List[str]:
    """Canonical values of every figure in `text` (digits and spelled-out numbers)."""
    out = [_canon(m.group(1), m.group(2)) for m in _NUM.finditer(text)]
    for m in _WORDNUM.finditer(text):
        a = m.group(1).lower()
        v = _UNITS.get(a, _TENS.get(a, 0)) + (_UNITS.get((m.group(2) or "").lower(), 0))
        out.append(str(v))
    return out


def spelled_scale_words(text: str) -> List[str]:
    """Quantity words that imply a figure (million, dozens, doubled, twice...)."""
    return [m.group(1).lower() for m in _BIGWORD.finditer(text)]


def source_figures(source: str) -> Set[str]:
    vals = set(figures(source))
    # "1 in 4" style sources also allow each part; ranges "10-15" give both via the regex already
    return vals


def unsupported(texts: Iterable[str], source: Optional[str]) -> List[str]:
    """Figures in `texts` that the source does not contain (all figures when there is no source)."""
    allowed = source_figures(source) if source else set()
    src_lower = (source or "").lower()
    bad = []
    for t in texts:
        if not t:
            continue
        for v in figures(t):
            if v not in allowed:
                bad.append(v)
        for w in spelled_scale_words(t):
            stem = w.rstrip("sd") if w.startswith(("double", "triple", "quadruple")) else w.rstrip("s")
            if stem not in src_lower:
                bad.append(w)
    return list(dict.fromkeys(bad))


def _norm_words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9$%]+", text.lower().replace("’", "'"))


def copied_phrases(texts: Iterable[str], source: Optional[str], n: int = COPY_WORDS) -> List[str]:
    """Runs of n+ consecutive words that also appear in the source."""
    if not source:
        return []
    sw = _norm_words(source)
    grams = {" ".join(sw[i:i + n]) for i in range(len(sw) - n + 1)}
    hits = []
    for t in texts:
        w = _norm_words(t or "")
        for i in range(len(w) - n + 1):
            g = " ".join(w[i:i + n])
            if g in grams:
                hits.append(g)
                break
    return hits


def text_fields(obj) -> List[str]:
    """Every string inside a (nested) content dict, except media/meta fields."""
    skip = {"photo", "photos", "cover_photo", "cta_photo", "point_photos", "clips", "photo_queries", "clip_queries",
            "source", "source_title", "source_url", "date", "date_label", "out_name", "cover_style", "footer"}
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for x in obj:
            out += text_fields(x)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in skip:
                out += text_fields(v)
    return out
