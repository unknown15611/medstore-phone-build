"""MedStore local AI helpers: offline, stdlib only, no model file, no internet.

1) fuzzy matching of medicine names (char trigram cosine + inverted index)
2) classifying OCR text of a photo (prescription / medicine pack / invoice / other)
3) parsing prescription lines (dose, frequency, days, quantity)
4) classifying scanned codes (item code, barcode, QR, text)
Handwriting OCR is out of scope (done online by Gemini).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

# ---------------------------------------------------------------- text + fuzzy

_PUNCT_RE = re.compile(r"[^\w\s/+-]|_", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")


def norm(text):
    """Lowercase, strip accents, drop punctuation except - / +, collapse spaces."""
    if text is None:
        return ""
    s = unicodedata.normalize("NFKD", str(text).lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = _PUNCT_RE.sub(" ", s)
    return _SPACE_RE.sub(" ", s).strip()


def trigram_vector(text):
    """Char trigram counts of norm(text), padded with 2 leading and 1 trailing space."""
    s = norm(text)
    if not s:
        return {}
    s = "  " + s + " "
    return dict(Counter(s[i:i + 3] for i in range(len(s) - 2)))


def _sq(vec):
    return sum(c * c for c in vec.values())


def similarity(a, b):
    """Cosine similarity of trigram vectors, 0.0..1.0."""
    va, vb = trigram_vector(a), trigram_vector(b)
    if not va or not vb:
        return 0.0
    if norm(a) == norm(b):
        return 1.0
    if len(va) > len(vb):
        va, vb = vb, va
    dot = sum(c * vb.get(t, 0) for t, c in va.items())
    return min(1.0, dot / math.sqrt(_sq(va) * _sq(vb)))


_INDEX_CACHE = {}  # (id(list), len) -> (list ref, norms, postings); max 4 entries
_CACHE_MAX = 4


def _build_index(candidates):
    sqnorms = []
    postings = {}
    for i, cand in enumerate(candidates):
        vec = trigram_vector(cand)
        sqnorms.append(_sq(vec))
        for tri, cnt in vec.items():
            postings.setdefault(tri, []).append((i, cnt))
    return sqnorms, postings


def _get_index(candidates):
    key = (id(candidates), len(candidates))
    hit = _INDEX_CACHE.get(key)
    if hit is not None and hit[0] is candidates:
        return hit[1], hit[2]
    sqnorms, postings = _build_index(candidates)
    while len(_INDEX_CACHE) >= _CACHE_MAX:
        _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
    # Keep a reference to the list so its id cannot be reused while cached.
    _INDEX_CACHE[key] = (candidates, sqnorms, postings)
    return sqnorms, postings


def best_matches(query, candidates, k=5, min_score=0.3):
    """Return up to k (score, index) tuples, best first, score >= min_score."""
    qv = trigram_vector(query)
    if not qv or not candidates or k <= 0:
        return []
    sqnorms, postings = _get_index(candidates)
    qsq = _sq(qv)
    dots = {}
    for tri, qc in qv.items():
        for idx, cc in postings.get(tri, ()):
            dots[idx] = dots.get(idx, 0) + qc * cc
    out = []
    for idx, dot in dots.items():
        if sqnorms[idx] == 0:
            continue
        score = min(1.0, dot / math.sqrt(qsq * sqnorms[idx]))
        if score >= min_score:
            out.append((score, idx))
    out.sort(key=lambda t: (-t[0], t[1]))
    return out[:k]


# ---------------------------------------------------------------- classifier

_RX_WORDS = ["rx", "rx.", "prescription", "nuskha", "nuskhah", "dr", "dr.", "doctor",
             "tab", "tab.", "tablet", "tablets", "cap", "cap.", "capsule", "syp", "syp.",
             "syrup", "inj", "inj.", "injection", "drops", "bd", "od", "tds", "qid", "hs",
             "sos", "sig", "days", "follow", "x"]
_PACK_WORDS = ["batch", "b.no", "batch no", "mfg", "mfd", "manufactured", "exp", "expiry",
               "exp.", "mrp", "rs", "pkr", "pack", "strip", "blister", "each", "dosage",
               "contains", "storage"]
_INV_WORDS = ["invoice", "inv", "invoice no", "s.no", "sr", "qty", "quantity", "rate",
              "amount", "total", "sales", "tax", "gst", "ntn", "strn", "discount", "net",
              "bill", "supplier", "subtotal", "unit"]


def _word_re(word):
    return re.compile(r"(?<![a-z0-9])" + re.escape(word).replace(r"\ ", r"\s+") + r"(?![a-z0-9])")


_GROUPS = {
    "rx": [_word_re(w) for w in _RX_WORDS]
          + [re.compile(r"\d\s*mg(?![a-z0-9])"), re.compile(r"\d\s*days?(?![a-z0-9])")],
    "pack": [_word_re(w) for w in _PACK_WORDS],
    "invoice": [_word_re(w) for w in _INV_WORDS],
}


def classify_text(text):
    """Keyword scoring of OCR text -> {"kind": ..., "scores": {...}}."""
    low = (text or "").lower()
    scores = {g: sum(1 for rx in res if rx.search(low)) for g, res in _GROUPS.items()}
    kind = "other"
    best = 0
    for g in ("rx", "pack", "invoice"):  # tie order
        if scores[g] > best:
            kind, best = g, scores[g]
    return {"kind": kind, "scores": scores}


# ---------------------------------------------------------------- rx parser

_FORMS = {"tab": "tablet", "tabs": "tablet", "tablet": "tablet", "tablets": "tablet",
          "cap": "capsule", "caps": "capsule", "capsule": "capsule", "capsules": "capsule",
          "syp": "syrup", "syrup": "syrup", "inj": "injection", "injection": "injection",
          "drops": "drops", "drop": "drops", "cream": "cream", "oint": "ointment",
          "ointment": "ointment", "susp": "suspension", "suspension": "suspension",
          "sachet": "sachet", "neb": "neb", "gel": "gel"}
_FORM_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(_FORMS, key=len, reverse=True))
                      + r")\b\.?", re.I)
_NUM = r"\d+(?:\.\d+)?"
_STRENGTH_RE = re.compile(
    r"(?<![\d.])(" + _NUM + r")\s*(mcg|mg|ml|iu|g|%)(?![a-z])"
    r"(?:\s*/\s*(" + _NUM + r")?\s*(mcg|mg|ml|iu|g)(?![a-z]))?", re.I)
_PATTERN_RE = re.compile(r"(?<![\d.])([0-3])\s*([-+])\s*([0-3])\s*\2\s*([0-3])(?![\d.]|\s*[-+]\s*\d)")
_FREQ_WORDS = {"od": "OD", "qd": "OD", "once daily": "OD", "once a day": "OD",
               "bd": "BD", "bid": "BD", "twice": "BD", "tds": "TDS", "tid": "TDS",
               "thrice": "TDS", "qid": "QID", "qds": "QID", "hs": "HS", "sos": "SOS"}
_PER_DAY = {"OD": 1, "BD": 2, "TDS": 3, "QID": 4, "HS": 1, "SOS": None}
_FREQ_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(
    (w.replace(" ", r"\s+") for w in _FREQ_WORDS), key=len, reverse=True)) + r")(?![a-z0-9])", re.I)
_DAYS_RE = re.compile(r"(?<![\d.])(\d+)\s*(days?|din|dino|weeks?|hafta|haftay)(?![a-z])", re.I)
_QTY_RES = [
    re.compile(r"(?<![a-z])qty\s*[:=]?\s*(\d+)", re.I),
    re.compile(r"#\s*(\d+)"),
    re.compile(r"(?<![a-z0-9])x\s*(\d+)(?!\d)(?!\s*(?:days?|din|dino|weeks?|hafta|mg|mcg|ml|iu|g\b|%))", re.I),
]
_QTY_UNITS_RE = re.compile(r"(?<![\d.])(\d+)\s*(?:tabs?|tablets?|caps?|capsules?|pcs|pieces)\b", re.I)
_NUMBERING_RE = re.compile(r"^\s*(?:\d{1,2}\s*[.)]\s+|[-*•]\s+)")


def _clean_strength(m):
    s = m.group(1) + " " + m.group(2).lower()
    if m.group(4):
        s += "/" + (m.group(3) + " " if m.group(3) else "") + m.group(4).lower()
    return s


def _parse_line(line):
    form_m = _FORM_RE.search(line)
    str_m = _STRENGTH_RE.search(line)
    pat_m = _PATTERN_RE.search(line)
    word_m = _FREQ_RE.search(line)
    if not (form_m or str_m or pat_m or word_m):
        return None
    freq, per_day = "", None
    freq_m = pat_m or word_m
    if pat_m:
        a, sep, b, c = (pat_m.group(1), pat_m.group(2), pat_m.group(3), pat_m.group(4))
        freq = a + sep + b + sep + c
        per_day = int(a) + int(b) + int(c)
    elif word_m:
        freq = _FREQ_WORDS[re.sub(r"\s+", " ", word_m.group(1).lower())]
        per_day = _PER_DAY[freq]
    days, days_m = None, _DAYS_RE.search(line)
    if days_m:
        days = int(days_m.group(1)) * (7 if days_m.group(2).lower().startswith(("w", "h")) else 1)
    qty, qty_m = None, None
    for rx in _QTY_RES:
        qty_m = rx.search(line)
        if qty_m:
            qty = int(qty_m.group(1))
            break
    if qty is None and not freq:
        qty_m = _QTY_UNITS_RE.search(line)  # "10 tabs": only when no frequency (else it is a dose)
        if qty_m:
            qty = int(qty_m.group(1))
    if qty is None:
        qty = frequency_qty(per_day, days)
    # Name: words before the first strength/frequency/days/qty marker, minus form words.
    marks = [m.start() for m in (str_m, freq_m, days_m, qty_m) if m]
    prefix = line[:min(marks)] if marks else line
    prefix = _NUMBERING_RE.sub("", prefix)
    prefix = re.sub(r"^\s*rx\b\.?:?", "", prefix, flags=re.I)
    prefix = _FORM_RE.sub(" ", prefix)
    prefix = re.sub(r"[^\w\s/+-]|_", " ", prefix)
    name = _SPACE_RE.sub(" ", prefix).strip(" -/+").title()
    return {"raw": line, "name": name, "strength": _clean_strength(str_m) if str_m else "",
            "form": _FORMS[form_m.group(1).lower()] if form_m else "",
            "frequency": freq, "per_day": per_day, "days": days, "qty": qty}


def parse_rx_lines(text):
    """Parse prescription text into a list of medicine-line dicts."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        item = _parse_line(line)
        if item:
            out.append(item)
    return out


def frequency_qty(per_day, days):
    """Total quantity = per_day * days, or None if either is unknown."""
    if per_day is None or days is None:
        return None
    return per_day * days


# ---------------------------------------------------------------- scan codes

_ITEM_RE = re.compile(r"^(?:itm|ev)[\d-]", re.I)
_DIGITS_RE = re.compile(r"^[0-9]+$")
_GS1_RE = re.compile(r"\(01\)\d{14}")


def classify_scan_code(code):
    """Return "item", "barcode", "qr" or "text" for a scanned code string."""
    c = (code or "").strip()
    if not c:
        return "text"
    if _ITEM_RE.match(c):
        return "item"
    if (_DIGITS_RE.match(c) and len(c) in (8, 12, 13, 14)) or _GS1_RE.search(c):
        return "barcode"
    if "|" in c or c.lower().startswith("http") or len(c) > 40:
        return "qr"
    return "text"
