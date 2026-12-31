"""Lexicon-based sentiment analysis for review text (F03).

Deterministic, dependency-free sentiment scoring for German and English
review texts. The analyzer combines a weighted word lexicon with emoji
signals, negation handling ("nicht gut", "not bad") and intensifier
handling ("sehr gut", "extremely good").

Usage:
    from core.processors.sentiment import analyze_sentiment, summarize_sentiment

    result = analyze_sentiment("Das Essen war ausgezeichnet!")
    summary = summarize_sentiment([{"review_text": "Top service", "rating": 5}])
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Lexicons
# ---------------------------------------------------------------------------

# Positive terms: token -> weight (2.0 strong, 1.0 standard, 0.5 mild)
POSITIVE_LEXICON: Dict[str, float] = {
    # German - strong
    "ausgezeichnet": 2.0,
    "hervorragend": 2.0,
    "fantastisch": 2.0,
    "großartig": 2.0,
    "grossartig": 2.0,
    "perfekt": 2.0,
    "exzellent": 2.0,
    "erstklassig": 2.0,
    # German - standard
    "spitze": 1.5,
    "top": 1.5,
    "super": 1.5,
    "toll": 1.5,
    "prima": 1.5,
    "wunderbar": 1.5,
    "wundervoll": 1.5,
    "empfehlenswert": 1.5,
    "angenehm": 1.0,
    "freundlich": 1.0,
    "hilfsbereit": 1.0,
    "professionell": 1.0,
    "kompetent": 1.0,
    "sauber": 1.0,
    "ordentlich": 1.0,
    "lecker": 1.0,
    "köstlich": 1.0,
    "koestlich": 1.0,
    "frisch": 1.0,
    "gemütlich": 1.0,
    "gemuetlich": 1.0,
    "nett": 1.0,
    "geduldig": 1.0,
    "schnell": 1.0,
    "gut": 1.0,
    "gute": 1.0,
    "gutes": 1.0,
    "guten": 1.0,
    "beste": 1.5,
    "bester": 1.5,
    "bestes": 1.5,
    "besser": 1.0,
    "zufrieden": 1.0,
    "empfehlen": 1.0,
    "empfehle": 1.0,
    "weiterempfehlen": 1.5,
    "danke": 0.5,
    "dankeschön": 0.5,
    "akzeptabel": 0.5,
    "vertretbar": 0.5,
    # English - strong
    "excellent": 2.0,
    "amazing": 2.0,
    "wonderful": 2.0,
    "outstanding": 2.0,
    "exceptional": 2.0,
    "brilliant": 2.0,
    "best": 1.5,
    # English - standard
    "great": 1.0,
    "good": 1.0,
    "nice": 1.0,
    "love": 1.0,
    "loved": 1.0,
    "friendly": 1.0,
    "helpful": 1.0,
    "professional": 1.0,
    "clean": 1.0,
    "fresh": 1.0,
    "delicious": 1.0,
    "tasty": 1.0,
    "fast": 1.0,
    "polite": 1.0,
    "recommend": 1.0,
    "recommended": 1.0,
    "comfortable": 1.0,
    "beautiful": 1.0,
    "happy": 1.0,
    "satisfied": 1.0,
    "quality": 1.0,
    "generous": 1.0,
    "welcoming": 1.0,
    # English - mild
    "ok": 0.5,
    "okay": 0.5,
    "decent": 0.5,
    "fine": 0.5,
    "acceptable": 0.5,
    "alright": 0.5,
    "satisfactory": 0.5,
}

# Negative terms: token -> weight (more negative = worse)
NEGATIVE_LEXICON: Dict[str, float] = {
    # German - strong
    "schrecklich": 2.0,
    "furchtbar": 2.0,
    "grauenhaft": 2.0,
    "katastrophal": 2.0,
    # German - standard/strong
    "enttäuschend": 1.5,
    "enttäuscht": 1.5,
    "unfreundlich": 1.5,
    "respektlos": 1.5,
    "armselig": 1.5,
    "peinlich": 1.5,
    "inakzeptabel": 1.5,
    "unmöglich": 1.5,
    "unmoeglich": 1.5,
    "zeitverschwendung": 1.5,
    "verschwendung": 1.5,
    "verschwendet": 1.5,
    # German - standard
    "schlecht": 1.0,
    "schlimm": 1.0,
    "langsam": 1.0,
    "teuer": 1.0,
    "überteuert": 1.0,
    "ueberteuert": 1.0,
    "schmutzig": 1.0,
    "unappetitlich": 1.0,
    "ärgerlich": 1.0,
    "aergerlich": 1.0,
    # English - strong
    "terrible": 2.0,
    "awful": 2.0,
    "horrible": 2.0,
    "worst": 2.0,
    "disgusting": 2.0,
    "appalling": 2.0,
    # English - standard
    "bad": 1.0,
    "rude": 1.0,
    "slow": 1.0,
    "expensive": 1.0,
    "overpriced": 1.0,
    "dirty": 1.0,
    "annoying": 1.0,
    "broken": 1.0,
    "ignored": 1.0,
    "forgotten": 1.0,
    "useless": 1.0,
    "waste": 1.0,
    "disappointing": 1.5,
    "disappointed": 1.5,
    "unacceptable": 1.5,
    "misleading": 1.5,
    "underwhelming": 1.0,
    # English - mild
    "mediocre": 0.5,
}

# Combined lookup table: token -> (weight, canonical_term)
_Lexicon: Dict[str, tuple] = {}
for _term, _weight in POSITIVE_LEXICON.items():
    _Lexicon[_term] = (_weight, _term)
for _term, _weight in NEGATIVE_LEXICON.items():
    _Lexicon[_term] = (-_weight, _term)

NEGATIONS = frozenset({
    "nicht", "kein", "keine", "keines", "nie", "niemals",
    "not", "no", "never", "none", "nothing", "nobody",
    "can't", "cannot", "don't", "doesn't", "didn't", "isn't",
    "aren't", "wasn't", "weren't", "won't", "wouldn't",
    "shouldn't", "haven't", "hasn't", "hadn't",
})

INTENSIFIERS = frozenset({
    "sehr", "extrem", "wirklich", "total", "absolut", "besonders",
    "very", "extremely", "really", "absolutely", "totally",
    "incredibly", "unglaublich",
})

POSITIVE_EMOJI = frozenset("😀😃😄😁😂😍🥰🙂😊👍❤🧡💛💚💙💜🌟⭐✨💪🙌👏🎉💯🔥🥳😻")
NEGATIVE_EMOJI = frozenset("😞😟😕🙁☹😢😭😠😡🤬👎💔😒🙄😤🤢🤮👿💩❌🚫😱")

# Suffixes tried when an inflected German/English form is not in the lexicon.
_SUFFIXES = ("en", "er", "es", "em", "e", "s", "ed", "ing", "d")

_TOKEN_RE = re.compile(r"[a-zäöüß0-9']+")

# Texts that carry no sentiment signal.
_EMPTY_TEXTS = {"", "n/a", "na", "-", "neu", "neu"}

# Label thresholds on the normalized score.
_POSITIVE_THRESHOLD = 0.25
_NEGATIVE_THRESHOLD = -0.25
_MIXED_BAND = 0.5


def _lookup(token: str) -> Optional[tuple]:
    """Look up a token in the lexicon, trying light suffix stripping."""
    if token in _Lexicon:
        return _Lexicon[token]
    if len(token) <= 3:
        return None
    for suffix in _SUFFIXES:
        if token.endswith(suffix):
            stem = token[: -len(suffix)]
            # Stem must still be a plausible word; lexicon membership is the
            # real guard against false positives from short stems.
            if len(stem) >= 3 and stem in _Lexicon:
                return _Lexicon[stem]
    return None


def label_for(score: float, positive_hits: int, negative_hits: int) -> str:
    """Map a normalized score plus hit counts to a sentiment label."""
    if positive_hits and negative_hits and abs(score) < _MIXED_BAND:
        return "mixed"
    if score >= _POSITIVE_THRESHOLD:
        return "positive"
    if score <= _NEGATIVE_THRESHOLD:
        return "negative"
    return "neutral"


def analyze_sentiment(text: Optional[str]) -> Dict[str, Any]:
    """Analyze a single review text.

    Args:
        text: The review text (German or English). ``None``, empty strings
            and placeholder values like ``"N/A"`` are treated as neutral
            with zero confidence.

    Returns:
        A dictionary with keys ``score`` (normalized to [-1, 1]),
        ``label`` (positive/neutral/negative/mixed), ``confidence``
        (0..1), ``positive_terms``, ``negative_terms`` (canonical lexicon
        terms sorted by effective weight) and ``hits`` (number of scored
        tokens including emoji).
    """
    empty: Dict[str, Any] = {
        "score": 0.0,
        "label": "neutral",
        "confidence": 0.0,
        "positive_terms": [],
        "negative_terms": [],
        "hits": 0,
    }
    if not text or not isinstance(text, str):
        return empty
    stripped = text.strip()
    if stripped.lower() in _EMPTY_TEXTS:
        return empty

    lowered = stripped.lower()
    raw = 0.0
    hits = 0
    positive_hits = 0
    negative_hits = 0
    pos_terms: Counter = Counter()
    neg_terms: Counter = Counter()

    # Emoji signals (counted per code point; variation selectors ignored).
    for char in stripped:
        if char in POSITIVE_EMOJI:
            raw += 1.0
            hits += 1
            positive_hits += 1
        elif char in NEGATIVE_EMOJI:
            raw -= 1.0
            hits += 1
            negative_hits += 1

    # Word scan with negation/intensifier state.
    negation_tokens_left = 0
    intensifier_tokens_left = 0
    for token in _TOKEN_RE.findall(lowered):
        if token in NEGATIONS:
            negation_tokens_left = 3
            continue
        if token in INTENSIFIERS:
            intensifier_tokens_left = 2
            continue
        entry = _lookup(token)
        if entry is None:
            negation_tokens_left = max(0, negation_tokens_left - 1)
            intensifier_tokens_left = max(0, intensifier_tokens_left - 1)
            continue
        weight, canonical = entry
        if intensifier_tokens_left > 0:
            weight *= 1.5
            intensifier_tokens_left = 0
        if negation_tokens_left > 0:
            weight *= -0.8
            negation_tokens_left = 0
        raw += weight
        hits += 1
        if weight > 0:
            positive_hits += 1
            pos_terms[canonical] += weight
        else:
            negative_hits += 1
            neg_terms[canonical] += -weight

    if hits == 0:
        return empty

    score = raw / (2.0 * math.sqrt(hits))
    score = max(-1.0, min(1.0, score))
    score = round(score, 3)

    confidence = min(1.0, round(hits / 5.0 + (0.2 if len(stripped) >= 100 else 0.0), 2))

    return {
        "score": score,
        "label": label_for(score, positive_hits, negative_hits),
        "confidence": confidence,
        "positive_terms": [t for t, _ in pos_terms.most_common(5)],
        "negative_terms": [t for t, _ in neg_terms.most_common(5)],
        "hits": hits,
    }


def summarize_sentiment(reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate sentiment over a list of review dictionaries.

    Args:
        reviews: Review dictionaries as stored in crawl results. The text
            is read from ``review_text`` (fallback ``text``); reviews with
            missing or placeholder text are counted but not analyzed.

    Returns:
        A summary dictionary with ``total``, ``analyzed``,
        ``average_score`` (None when nothing was analyzed), ``label``,
        per-label ``counts``, and the most influential ``top_positive_terms``
        / ``top_negative_terms``.
    """
    total = 0
    analyzed = 0
    scores: List[float] = []
    counts = {"positive": 0, "neutral": 0, "negative": 0, "mixed": 0}
    pos_terms: Counter = Counter()
    neg_terms: Counter = Counter()

    for review in reviews or []:
        if not isinstance(review, dict):
            continue
        total += 1
        text = review.get("review_text")
        if text is None:
            text = review.get("text")
        result = analyze_sentiment(text if isinstance(text, str) else None)
        if result["hits"] == 0:
            # Reviews without analyzable text are counted in `total` only.
            continue
        analyzed += 1
        scores.append(result["score"])
        counts[result["label"]] = counts.get(result["label"], 0) + 1
        for term in result["positive_terms"]:
            pos_terms[term] += 1
        for term in result["negative_terms"]:
            neg_terms[term] += 1

    average_score: Optional[float] = None
    label = "neutral"
    if scores:
        average_score = round(sum(scores) / len(scores), 3)
        pos_hits = sum(1 for s in scores if s > 0)
        neg_hits = sum(1 for s in scores if s < 0)
        label = label_for(average_score, pos_hits, neg_hits)

    return {
        "total": total,
        "analyzed": analyzed,
        "average_score": average_score,
        "label": label,
        "counts": counts,
        "top_positive_terms": [t for t, _ in pos_terms.most_common(5)],
        "top_negative_terms": [t for t, _ in neg_terms.most_common(5)],
    }