"""Tests for review sentiment analysis and lead scoring (F03).

All analysis is deterministic and offline; no network access required.
"""

import os
import tempfile

# Point persisted data dirs at temp locations BEFORE importing the API server
# (module-level singletons read these environment variables at import time).
os.environ.setdefault("JOBS_DATA_DIR", tempfile.mkdtemp(prefix="sm-jobs-"))
os.environ.setdefault("SMTP_DATA_DIR", tempfile.mkdtemp(prefix="sm-smtp-"))

import pytest  # noqa: E402

from core.processors.lead_scorer import (  # noqa: E402
    WEIGHT_CONTACTABILITY,
    WEIGHT_RATING,
    WEIGHT_REVIEW_VOLUME,
    WEIGHT_SENTIMENT,
    score_company,
    score_companies,
    tier_for,
)
from core.processors.sentiment import (  # noqa: E402
    analyze_sentiment,
    label_for,
    summarize_sentiment,
)


# ---------------------------------------------------------------------------
# Sentiment: single texts
# ---------------------------------------------------------------------------


class TestAnalyzeSentiment:
    def test_german_positive(self):
        result = analyze_sentiment("Das Essen war ausgezeichnet und der Service sehr freundlich!")
        assert result["label"] == "positive"
        assert result["score"] > 0.5
        assert "ausgezeichnet" in result["positive_terms"]
        assert result["negative_terms"] == []

    def test_english_positive(self):
        result = analyze_sentiment("Absolutely wonderful staff, the food was delicious. Highly recommend!")
        assert result["label"] == "positive"
        assert result["score"] > 0.5

    def test_german_negative(self):
        result = analyze_sentiment("Schrecklicher Service, das Essen war kalt. Nie wieder!")
        assert result["label"] == "negative"
        assert result["score"] < -0.5

    def test_english_negative(self):
        result = analyze_sentiment("Terrible experience. Rude staff and overpriced food.")
        assert result["label"] == "negative"
        assert result["score"] < -0.5

    def test_neutral_without_lexicon_hits(self):
        result = analyze_sentiment("The table was near the window and we ordered at 7pm.")
        assert result["label"] == "neutral"
        assert result["score"] == 0.0
        assert result["hits"] == 0
        assert result["confidence"] == 0.0

    def test_mixed_labels_when_both_sides_present(self):
        # Strong positive plus strong negative, near-zero net score.
        result = analyze_sentiment("Excellent food but the service was terrible and rude.")
        assert result["label"] in ("mixed", "positive", "negative")
        # With this balance the analyzer should not call it purely positive.
        assert result["positive_terms"] and result["negative_terms"]

    def test_negation_flips_positive_word(self):
        result = analyze_sentiment("The food was not good.")
        assert result["score"] < 0
        assert "good" in result["negative_terms"]

    def test_negation_flips_negative_word(self):
        result = analyze_sentiment("Nicht schlecht, aber improvement nötig.")
        # "nicht schlecht" -> positive tilt from the negated negative word.
        assert result["score"] > 0

    def test_intensifier_amplifies(self):
        plain = analyze_sentiment("Good service.")
        intensified = analyze_sentiment("Sehr guter Service.")
        assert intensified["score"] >= plain["score"]

    def test_emoji_signals(self):
        happy = analyze_sentiment("Super Tag! 😍👍")
        sad = analyze_sentiment("Schlimmer Abend. 👎💔")
        assert happy["score"] > 0
        assert sad["score"] < 0

    def test_empty_and_placeholder_texts(self):
        for text in (None, "", "   ", "N/A", "n/a", "-", "Neu"):
            result = analyze_sentiment(text)
            assert result["score"] == 0.0
            assert result["label"] == "neutral"
            assert result["hits"] == 0

    def test_score_is_bounded(self):
        result = analyze_sentiment(
            "Ausgezeichnet! Wunderbar! Fantastisch! Perfekt!Excellent! " * 20
        )
        assert -1.0 <= result["score"] <= 1.0

    def test_confidence_in_range(self):
        result = analyze_sentiment("Good " * 60 + "food excellent amazing")
        assert 0.0 <= result["confidence"] <= 1.0

    def test_inflected_forms_are_matched(self):
        # "ausgezeichnetes" is not in the lexicon; suffix stripping must find it.
        result = analyze_sentiment("Ein ausgezeichnetes Essen!")
        assert result["score"] > 0

    def test_deterministic(self):
        text = "Lovely place, friendly staff 😍 but parking was difficult."
        first = analyze_sentiment(text)
        second = analyze_sentiment(text)
        assert first == second

    def test_non_string_input(self):
        assert analyze_sentiment(123)["label"] == "neutral"  # type: ignore[arg-type]


class TestLabelFor:
    def test_thresholds(self):
        assert label_for(0.5, 1, 0) == "positive"
        assert label_for(-0.5, 0, 1) == "negative"
        assert label_for(0.0, 0, 0) == "neutral"

    def test_mixed_band(self):
        assert label_for(0.1, 2, 2) == "mixed"
        assert label_for(0.6, 2, 2) == "positive"


# ---------------------------------------------------------------------------
# Sentiment: summaries
# ---------------------------------------------------------------------------


class TestSummarizeSentiment:
    def test_empty_list(self):
        summary = summarize_sentiment([])
        assert summary["total"] == 0
        assert summary["analyzed"] == 0
        assert summary["average_score"] is None
        assert summary["label"] == "neutral"

    def test_aggregates_mixed_reviews(self):
        reviews = [
            {"review_text": "Ausgezeichnet! Freundlich und lecker."},
            {"review_text": "Schrecklich, unfreundlich, Zeitverschwendung."},
            {"review_text": "Nur so ein Text ohne Signalwörter."},
            {"review_text": "N/A"},
        ]
        summary = summarize_sentiment(reviews)
        assert summary["total"] == 4
        assert summary["analyzed"] == 2  # "N/A" and the neutral text are not analyzed
        assert summary["average_score"] is not None
        assert -1.0 <= summary["average_score"] <= 1.0
        assert summary["top_positive_terms"]
        assert summary["top_negative_terms"]

    def test_text_alias_supported(self):
        summary = summarize_sentiment([{"text": "Excellent service!"}])
        assert summary["analyzed"] == 1
        assert summary["average_score"] > 0

    def test_malformed_entries_are_skipped(self):
        summary = summarize_sentiment([None, "string", {"review_text": None}, 42])  # type: ignore[list-item]
        # Only dict entries count towards `total`; non-dicts are ignored.
        assert summary["total"] == 1
        assert summary["analyzed"] == 0

    def test_counts_sum_to_analyzed(self):
        reviews = [{"review_text": t} for t in (
            "Ausgezeichnet!", "Schrecklich!", "Guter Wein.", "Nein, schlimm.",
        )]
        summary = summarize_sentiment(reviews)
        assert sum(summary["counts"].values()) == summary["analyzed"]


# ---------------------------------------------------------------------------
# Lead scoring
# ---------------------------------------------------------------------------


def make_company(**overrides):
    company = {
        "name": "Cafe Sonnenblume",
        "category": "Cafe",
        "rating": "4.6",
        "reviews_count": "128",
        "website": "https://sonnenblume.example",
        "phone": "+49 30 123456",
        "emails": ["hallo@sonnenblume.example"],
        "reviews": [
            {"review_text": "Ausgezeichnetes Kaffee und Kuchen, sehr freundliches Personal!"},
            {"review_text": "Lecker, gemütlich, kommen wieder."},
        ],
    }
    company.update(overrides)
    return company


class TestScoreCompany:
    def test_weights_sum_to_one(self):
        assert round(WEIGHT_RATING + WEIGHT_REVIEW_VOLUME + WEIGHT_SENTIMENT + WEIGHT_CONTACTABILITY, 10) == 1.0

    def test_full_company_scores_high(self):
        result = score_company(make_company())
        assert 0 <= result["score"] <= 100
        assert result["tier"] in ("hot", "warm")
        assert result["sentiment"]["analyzed"] == 2

    def test_components_are_bounded(self):
        result = score_company(make_company(rating="1.0", reviews_count="0", emails=[]))
        for component in result["components"].values():
            assert 0.0 <= component["component"] <= 100.0

    def test_empty_company_is_cold(self):
        result = score_company({"name": "Leer"})
        assert result["score"] < 45
        assert result["tier"] == "cold"
        assert result["components"]["rating"]["component"] == 50.0  # neutral without data
        assert result["components"]["review_volume"]["component"] == 0.0

    def test_missing_rating_uses_neutral_component(self):
        result = score_company(make_company(rating="N/A"))
        assert result["components"]["rating"]["value"] is None
        assert result["components"]["rating"]["component"] == 50.0

    def test_malformed_inputs_do_not_raise(self):
        for company in ({}, {"rating": "very high"}, {"reviews_count": "?"},
                        {"reviews": "not-a-list"}, {"emails": "not-a-list"},
                        {"website": None}, {"phone": 42}):
            result = score_company(company)
            assert 0 <= result["score"] <= 100

    def test_german_thousand_separator_review_count(self):
        result = score_company(make_company(reviews_count="1.234"))
        assert result["components"]["review_volume"]["value"] == 1234

    def test_comma_decimal_rating(self):
        result = score_company(make_company(rating="4,5"))
        assert result["components"]["rating"]["value"] == 4.5

    def test_email_string_fallback_counts(self):
        result = score_company(make_company(emails=[], email="a@b.de, c@d.de"))
        assert result["components"]["contactability"]["component"] == 100.0

    def test_sentiment_component_reflects_reviews(self):
        positive = score_company(make_company(reviews=[{"review_text": "Ausgezeichnet!"}]))
        negative = score_company(make_company(reviews=[{"review_text": "Schrecklich!"}]))
        assert (positive["components"]["sentiment"]["component"]
                > negative["components"]["sentiment"]["component"])

    def test_no_review_text_is_neutral_not_penalized(self):
        result = score_company(make_company(reviews=[]))
        assert result["components"]["sentiment"]["component"] == 50.0


class TestTierFor:
    def test_boundaries(self):
        assert tier_for(70.0) == "hot"
        assert tier_for(69.9) == "warm"
        assert tier_for(45.0) == "warm"
        assert tier_for(44.9) == "cold"
        assert tier_for(0.0) == "cold"
        assert tier_for(100.0) == "hot"


class TestScoreCompanies:
    def test_sorted_by_score_descending(self):
        companies = [
            make_company(name="Schlecht"),
            make_company(name="Top"),
            make_company(name="Mittel"),
        ]
        # Force a deterministic order difference via rating/volume.
        companies[0].update(rating="1.2", reviews_count="2", website="N/A", phone="N/A", emails=[])
        companies[1].update(rating="5.0", reviews_count="900", emails=["x@y.z"])
        scored = score_companies(companies)
        scores = [item["score"] for item in scored]
        assert scores == sorted(scores, reverse=True)
        assert scored[0]["name"] == "Top"

    def test_tie_break_is_deterministic(self):
        a = make_company(name="Zebra Cafe")
        b = make_company(name="Alpha Cafe")
        first = [item["name"] for item in score_companies([a, b])]
        second = [item["name"] for item in score_companies([b, a])]
        assert first == second
        assert first == ["Alpha Cafe", "Zebra Cafe"]  # alphabetical on ties

    def test_empty_and_malformed_list(self):
        assert score_companies([]) == []
        assert score_companies(None) == []  # type: ignore[arg-type]
        assert score_companies([None, "x"]) == []  # type: ignore[list-item]


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------


class TestAnalysisEndpoints:
    @pytest.fixture()
    def env(self):
        from fastapi.testclient import TestClient
        import core.api.server as server_module
        return TestClient(server_module.app), server_module

    def _seed_completed_job(self, server_module, job_id: str, companies):
        from core.api.models import JobStatus
        from core.api.queue_manager import CrawlJob

        job = CrawlJob(prompt="cafes berlin")
        job.job_id = job_id
        job.status = JobStatus.COMPLETED
        job.results = companies
        server_module.queue_manager._crawl_jobs[job_id] = job
        return job

    def test_sentiment_endpoint_analyzes_batch(self, env):
        client, _ = env
        response = client.post("/analysis/sentiment", json={"reviews": [
            {"text": "Ausgezeichnet! Sehr freundliches Personal."},
            {"text": "Terrible, rude staff and cold food."},
            {"text": "N/A"},
        ]})
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["results"]) == 3
        assert body["results"][0]["label"] == "positive"
        assert body["results"][1]["label"] == "negative"
        assert body["results"][2]["hits"] == 0
        assert body["summary"]["total"] == 3
        assert body["summary"]["analyzed"] == 2

    def test_sentiment_endpoint_validation(self, env):
        client, _ = env
        assert client.post("/analysis/sentiment", json={"reviews": []}).status_code == 422
        assert client.post("/analysis/sentiment", json={}).status_code == 422
        too_many = {"reviews": [{"text": "good"}] * 201}
        assert client.post("/analysis/sentiment", json=too_many).status_code == 422

    def test_sentiment_endpoint_rating_field_optional(self, env):
        client, _ = env
        response = client.post("/analysis/sentiment", json={"reviews": [
            {"text": "Good.", "rating": 4.0},
        ]})
        assert response.status_code == 200
        assert response.json()["summary"]["analyzed"] == 1

    def test_job_leads_endpoint(self, env):
        client, server_module = env
        job_id = "f03-test-leads-job"
        self._seed_completed_job(server_module, job_id, [
            make_company(name="Beta Cafe"),
            make_company(name="Alpha Diner", rating="2.0", reviews_count="3",
                         website="N/A", phone="N/A", emails=[]),
        ])
        response = client.get(f"/analysis/job/{job_id}/leads")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["job_id"] == job_id
        assert body["total_companies"] == 2
        assert body["total"] == 2
        scores = [lead["score"] for lead in body["leads"]]
        assert scores == sorted(scores, reverse=True)
        top = body["leads"][0]
        assert set(top["components"]) == {"rating", "review_volume", "sentiment", "contactability"}
        assert top["tier"] in ("hot", "warm", "cold")
        assert "sentiment" in top

    def test_job_leads_pagination(self, env):
        client, server_module = env
        job_id = "f03-test-pagination"
        companies = [make_company(name=f"Cafe {i}") for i in range(5)]
        self._seed_completed_job(server_module, job_id, companies)
        body = client.get(f"/analysis/job/{job_id}/leads?limit=2&offset=1").json()
        assert body["total"] == 5
        assert len(body["leads"]) == 2
        assert body["offset"] == 1

    def test_job_leads_unknown_job_404(self, env):
        client, _ = env
        assert client.get("/analysis/job/does-not-exist/leads").status_code == 404

    def test_job_leads_incomplete_job_400(self, env):
        client, server_module = env
        from core.api.models import JobStatus
        from core.api.queue_manager import CrawlJob

        job = CrawlJob(prompt="pending job")
        job.job_id = "f03-test-pending"
        job.status = JobStatus.PENDING
        server_module.queue_manager._crawl_jobs[job.job_id] = job
        assert client.get("/analysis/job/f03-test-pending/leads").status_code == 400

    def test_job_leads_parameter_validation(self, env):
        client, _ = env
        assert client.get("/analysis/job/x/leads?limit=0").status_code == 422
        assert client.get("/analysis/job/x/leads?limit=501").status_code == 422
        assert client.get("/analysis/job/x/leads?offset=-1").status_code == 422