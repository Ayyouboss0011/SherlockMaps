"""Lead scoring for crawled companies (F03).

Computes a deterministic 0-100 lead score per company from review data
(rating, review count, review sentiment) and contactability signals
(website, email, phone). The score is meant to rank crawled leads by
outreach value; every component is reported so the result stays explainable.

Usage:
    from core.processors.lead_scorer import score_company, score_companies

    result = score_company({"name": "Cafe Sonnenblume", "rating": "4.6", ...})
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from core.processors.sentiment import summarize_sentiment

# Factor weights (must sum to 1.0).
WEIGHT_RATING = 0.30
WEIGHT_REVIEW_VOLUME = 0.15
WEIGHT_SENTIMENT = 0.35
WEIGHT_CONTACTABILITY = 0.20

# Tiers by score.
TIER_HOT = "hot"
TIER_WARM = "warm"
TIER_COLD = "cold"
_TIER_THRESHOLDS = ((70.0, TIER_HOT), (45.0, TIER_WARM))


def _parse_float(value: Any) -> Optional[float]:
    """Parse a rating-like value ('4.5', 4.5, '4,5') into a float."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", ".")
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _parse_int(value: Any) -> Optional[int]:
    """Parse a review-count-like value ('1.234', 87, 'N/A') into an int."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or cleaned.upper() in {"N/A", "NA", "-"}:
            return None
        # German thousand separators: 1.234 -> 1234
        digits = cleaned.replace(".", "").replace(",", "")
        if digits.isdigit():
            return int(digits)
        try:
            return int(float(cleaned))
        except ValueError:
            return None
    return None


def _rating_component(rating: Optional[float]) -> Dict[str, Any]:
    """Map a 0-5 star rating to a 0-100 component (no rating: neutral 50)."""
    if rating is None:
        return {"value": None, "component": 50.0, "detail": "no rating"}
    clamped = max(0.0, min(5.0, rating))
    component = round(clamped / 5.0 * 100.0, 1)
    return {"value": rating, "component": component, "detail": f"{rating:g}/5 stars"}


def _volume_component(review_count: Optional[int]) -> Dict[str, Any]:
    """Log-scaled review volume (0 reviews: 0, 500+: 100)."""
    if review_count is None or review_count <= 0:
        return {"value": review_count, "component": 0.0, "detail": "no reviews"}
    # log10 scale: 1 review ~ 0, 10 ~ 33, 100 ~ 67, 1000 ~ 100
    component = round(min(100.0, math.log10(review_count + 1) / 3.0 * 100.0), 1)
    return {"value": review_count, "component": component, "detail": f"{review_count} reviews"}


def _sentiment_component(summary: Dict[str, Any]) -> Dict[str, Any]:
    """Map average review sentiment (-1..1) to a 0-100 component.

    No analyzable review text: neutral 50 (unknown, not penalized).
    """
    average = summary.get("average_score")
    if average is None:
        return {"value": None, "component": 50.0, "detail": "no review text"}
    component = round((average + 1.0) / 2.0 * 100.0, 1)
    return {
        "value": average,
        "component": component,
        "detail": f"sentiment {average:+.2f} ({summary.get('label', 'neutral')})",
    }


def _contactability_component(company: Dict[str, Any]) -> Dict[str, Any]:
    """Score contact channels: website 40, email 40, phone 20 (capped 100)."""
    signals: List[str] = []
    points = 0.0
    website = company.get("website")
    if isinstance(website, str) and website.strip() and website.strip().upper() not in {"N/A", "NA", "-"}:
        points += 40.0
        signals.append("website")
    emails: List[str] = []
    raw_emails = company.get("emails")
    if isinstance(raw_emails, list):
        emails = [e for e in raw_emails if isinstance(e, str) and "@" in e]
    raw_email = company.get("email")
    if isinstance(raw_email, str):
        emails.extend(part.strip() for part in raw_email.split(",") if "@" in part)
    if emails:
        points += 40.0
        signals.append("email")
    phone = company.get("phone")
    if isinstance(phone, str) and phone.strip() and phone.strip().upper() not in {"N/A", "NA", "-"}:
        points += 20.0
        signals.append("phone")
    component = min(100.0, points)
    detail = ", ".join(signals) if signals else "no contact channels"
    return {"value": component, "component": component, "detail": detail}


def tier_for(score: float) -> str:
    """Map a 0-100 score to a lead tier (hot/warm/cold)."""
    for threshold, tier in _TIER_THRESHOLDS:
        if score >= threshold:
            return tier
    return TIER_COLD


def score_company(company: Dict[str, Any]) -> Dict[str, Any]:
    """Compute a lead score for one company dictionary.

    Args:
        company: A company result as stored by the crawler (keys ``name``,
            ``rating``, ``reviews_count``, ``reviews``, ``website``,
            ``email``/``emails``, ``phone``). Unknown or missing keys are
            handled gracefully; the result never raises for malformed data.

    Returns:
        A dictionary with ``score`` (0-100, rounded to 1 decimal),
        ``tier`` (hot/warm/cold), ``components`` (per-factor breakdown with
        weights), ``sentiment`` (the review sentiment summary) and
        ``name``.
    """
    if not isinstance(company, dict):
        company = {}

    rating = _parse_float(company.get("rating"))
    review_count = _parse_int(company.get("reviews_count"))
    reviews = company.get("reviews")
    if not isinstance(reviews, list):
        reviews = []
    sentiment_summary = summarize_sentiment(reviews)

    rating_comp = _rating_component(rating)
    volume_comp = _volume_component(review_count)
    sentiment_comp = _sentiment_component(sentiment_summary)
    contact_comp = _contactability_component(company)

    score = (
        WEIGHT_RATING * rating_comp["component"]
        + WEIGHT_REVIEW_VOLUME * volume_comp["component"]
        + WEIGHT_SENTIMENT * sentiment_comp["component"]
        + WEIGHT_CONTACTABILITY * contact_comp["component"]
    )
    score = round(max(0.0, min(100.0, score)), 1)

    return {
        "name": company.get("name") or company.get("company_name") or "N/A",
        "score": score,
        "tier": tier_for(score),
        "components": {
            "rating": {**rating_comp, "weight": WEIGHT_RATING},
            "review_volume": {**volume_comp, "weight": WEIGHT_REVIEW_VOLUME},
            "sentiment": {**sentiment_comp, "weight": WEIGHT_SENTIMENT},
            "contactability": {**contact_comp, "weight": WEIGHT_CONTACTABILITY},
        },
        "sentiment": sentiment_summary,
    }


def score_companies(companies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Score a list of companies, sorted by score descending.

    Ties are broken by company name so the output is deterministic.
    """
    scored = [score_company(c) for c in companies or [] if isinstance(c, dict)]
    scored.sort(key=lambda item: (-item["score"], str(item["name"]).lower()))
    return scored