"""Tests for scheduled crawls with new-opening detection (F02).

All crawl execution is faked; no network access or browser is required.
"""

import asyncio
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

# Point persisted data dirs at temp locations BEFORE importing the API server
# (module-level singletons read these environment variables at import time).
os.environ.setdefault("JOBS_DATA_DIR", tempfile.mkdtemp(prefix="sm-jobs-"))
os.environ.setdefault("SMTP_DATA_DIR", tempfile.mkdtemp(prefix="sm-smtp-"))
os.environ.setdefault("SCHEDULES_DATA_DIR", tempfile.mkdtemp(prefix="sm-schedules-"))
# Keep the background scheduler loop from auto-starting inside TestClient tests.
os.environ.setdefault("SCHEDULER_ENABLED", "0")

from core.api.scheduler import (  # noqa: E402
    CrawlSchedule,
    ScheduleBusyError,
    ScheduleScheduler,
    ScheduleStore,
    company_key,
    compute_new_openings,
    normalize_domain,
    result_keys,
    scheduler_enabled,
    scheduler_tick_seconds,
    summarize_company,
)

_T0 = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    """Deterministic clock for scheduler tests, anchored at the real now."""

    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class FakeJob:
    """Stands in for a CrawlJob in scheduler tests."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self.status: str = "pending"
        self.results: list | None = None
        self.error: str | None = None


class FakeQueue:
    """Stands in for QueueManager (add_job / get_crawl_job)."""

    def __init__(self) -> None:
        self.jobs: dict[str, FakeJob] = {}
        self.added: list[dict] = []
        self._counter = 0

    async def add_job(self, **kwargs) -> FakeJob:
        self._counter += 1
        job = FakeJob(f"job-{self._counter:04d}")
        self.jobs[job.job_id] = job
        self.added.append(kwargs)
        return job

    async def get_crawl_job(self, job_id: str):
        return self.jobs.get(job_id)

    def complete(self, job_id: str, results) -> None:
        job = self.jobs[job_id]
        job.status = "completed"
        job.results = results

    def fail(self, job_id: str, error: str) -> None:
        job = self.jobs[job_id]
        job.status = "failed"
        job.error = error


def make_company(name: str, website: str = "", address: str = "") -> dict:
    return {"name": name, "website": website, "address": address,
            "category": "Cafe", "rating": "4.5"}


def make_store(tmp_path) -> ScheduleStore:
    return ScheduleStore(data_dir=str(tmp_path / "schedules"))


def make_scheduler(store, clock=None, queue=None):
    launched: list[str] = []
    scheduler = ScheduleScheduler(
        store=store,
        queue_manager=queue or FakeQueue(),
        launcher=launched.append,
        tick_seconds=1,
        clock=clock or FakeClock(),
    )
    return scheduler, launched


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Pure helpers: domain and company keys
# ---------------------------------------------------------------------------


class TestNormalizeDomain:
    def test_strips_scheme_www_path_and_query(self):
        assert normalize_domain("https://www.Example.com/page?q=1#x") == "example.com"

    def test_bare_domain(self):
        assert normalize_domain("example.com") == "example.com"

    def test_trailing_dot_and_port(self):
        assert normalize_domain("example.com.:8080") == "example.com"

    def test_placeholders_and_empty(self):
        assert normalize_domain("N/A") == ""
        assert normalize_domain("n/a") == ""
        assert normalize_domain("") == ""
        assert normalize_domain(None) == ""


class TestCompanyKey:
    def test_website_domain_is_primary_key(self):
        a = company_key(make_company("Cafe A", "https://cafe-a.de/x"))
        b = company_key(make_company("Different Name", "www.cafe-a.de"))
        assert a == b == "domain:cafe-a.de"

    def test_name_address_fallback_without_website(self):
        key = company_key(make_company("Cafe  B", "", "  Main   Str 1 "))
        assert key == "nameaddr:cafe b|main str 1"

    def test_fallback_is_case_and_space_insensitive(self):
        a = company_key(make_company("Cafe B", "N/A", "Main Str 1"))
        b = company_key(make_company("cafe   b", "", "main  str 1"))
        assert a == b

    def test_unidentifiable_company_returns_none(self):
        assert company_key({"name": "", "website": "N/A", "address": ""}) is None


class TestResultKeys:
    def test_dedupes_and_preserves_order(self):
        results = [
            make_company("A", "https://a.de"),
            make_company("B", "https://b.de"),
            make_company("A again", "https://a.de"),
            {"name": "", "website": "N/A"},
        ]
        assert result_keys(results) == ["domain:a.de", "domain:b.de"]


class TestComputeNewOpenings:
    def test_reports_only_unseen_companies(self):
        results = [make_company("Old", "https://old.de"),
                   make_company("New", "https://new.de")]
        openings = compute_new_openings(results, ["domain:old.de"])
        assert [o["name"] for o in openings] == ["New"]

    def test_duplicates_within_results_reported_once(self):
        results = [make_company("New", "https://new.de"),
                   make_company("New copy", "https://new.de")]
        openings = compute_new_openings(results, [])
        assert len(openings) == 1

    def test_empty_baseline_means_all_new(self):
        results = [make_company("A", "https://a.de")]
        assert len(compute_new_openings(results, [])) == 1

    def test_summary_fields_and_order(self):
        results = [make_company("Z", "https://z.de", "Addr 1"),
                   make_company("A", "https://a.de", "Addr 2")]
        openings = compute_new_openings(results, [])
        assert [o["name"] for o in openings] == ["Z", "A"]
        assert openings[0]["website"] == "https://z.de"
        assert openings[0]["category"] == "Cafe"


class TestSummarizeCompany:
    def test_extracts_display_fields(self):
        summary = summarize_company(make_company("X", "https://x.de", "Addr"))
        assert summary == {"name": "X", "website": "https://x.de",
                           "address": "Addr", "category": "Cafe", "rating": "4.5"}

    def test_company_name_alias(self):
        assert summarize_company({"company_name": "Y"})["name"] == "Y"


class TestEnvHelpers:
    def test_scheduler_enabled_defaults_to_true(self, monkeypatch):
        monkeypatch.delenv("SCHEDULER_ENABLED", raising=False)
        assert scheduler_enabled() is True

    @pytest.mark.parametrize("value", ["0", "false", "no", "off", "FALSE"])
    def test_scheduler_enabled_false_values(self, monkeypatch, value):
        monkeypatch.setenv("SCHEDULER_ENABLED", value)
        assert scheduler_enabled() is False

    def test_tick_seconds_defaults_and_floors(self, monkeypatch):
        monkeypatch.delenv("SCHEDULER_TICK_SECONDS", raising=False)
        assert scheduler_tick_seconds() == 30
        monkeypatch.setenv("SCHEDULER_TICK_SECONDS", "0")
        assert scheduler_tick_seconds() == 1
        monkeypatch.setenv("SCHEDULER_TICK_SECONDS", "abc")
        assert scheduler_tick_seconds() == 30


# ---------------------------------------------------------------------------
# CrawlSchedule serialization
# ---------------------------------------------------------------------------


class TestCrawlScheduleSerialization:
    def test_round_trip_preserves_all_fields(self):
        schedule = CrawlSchedule(
            schedule_id="abc",
            name="Berlin cafes",
            prompt="cafes berlin",
            interval_minutes=1440,
            created_at=_T0,
            updated_at=_T0,
            output_format="csv",
            headless=True,
            locale="en-US",
            max_results=50,
            track_reviews=False,
            auto_email_crawl=True,
            use_persistent_profile=True,
            enabled=False,
            last_run_at=_T0,
            next_run_at=_T0 + timedelta(days=1),
            last_job_id="job-1",
            last_status="completed",
            last_error=None,
            run_count=3,
            last_results_count=10,
            has_baseline=True,
            new_openings_count=2,
            known_keys=["domain:a.de"],
            last_new_openings=[{"name": "New", "detected_at": _T0.isoformat()}],
        )
        restored = CrawlSchedule.from_dict(json.loads(json.dumps(schedule.to_dict())))
        assert restored.schedule_id == "abc"
        assert restored.interval_minutes == 1440
        assert restored.output_format == "csv"
        assert restored.headless is True
        assert restored.locale == "en-US"
        assert restored.max_results == 50
        assert restored.track_reviews is False
        assert restored.auto_email_crawl is True
        assert restored.use_persistent_profile is True
        assert restored.enabled is False
        assert restored.last_run_at == _T0
        assert restored.next_run_at == _T0 + timedelta(days=1)
        assert restored.run_count == 3
        assert restored.has_baseline is True
        assert restored.known_keys == ["domain:a.de"]
        assert restored.last_new_openings[0]["name"] == "New"

    def test_from_dict_requires_created_at(self):
        with pytest.raises(ValueError):
            CrawlSchedule.from_dict({"name": "x"})


# ---------------------------------------------------------------------------
# ScheduleStore
# ---------------------------------------------------------------------------


class TestScheduleStore:
    def test_create_sets_next_run_after_one_interval(self, tmp_path):
        store = make_store(tmp_path)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 60})
        assert schedule.next_run_at is not None
        delta = schedule.next_run_at - schedule.created_at
        assert timedelta(minutes=59) < delta < timedelta(minutes=61)
        assert schedule.last_status == "never_run"
        assert schedule.run_count == 0

    def test_crud_lifecycle(self, tmp_path):
        store = make_store(tmp_path)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 30})
        assert store.get_schedule(schedule.schedule_id) is not None
        assert [s.schedule_id for s in store.list_schedules()] == [schedule.schedule_id]

        updated = store.update_schedule(schedule.schedule_id, {"name": "renamed"})
        assert updated.name == "renamed"

        assert store.delete_schedule(schedule.schedule_id) is True
        assert store.delete_schedule(schedule.schedule_id) is False
        assert store.get_schedule(schedule.schedule_id) is None

    def test_update_unknown_schedule_returns_none(self, tmp_path):
        store = make_store(tmp_path)
        assert store.update_schedule("missing", {"name": "x"}) is None

    def test_prompt_change_reschedules(self, tmp_path):
        store = make_store(tmp_path)
        schedule = store.create_schedule({"name": "n", "prompt": "old",
                                          "interval_minutes": 60})
        original_next = schedule.next_run_at
        updated = store.update_schedule(schedule.schedule_id, {"prompt": "new"})
        assert updated.next_run_at > original_next

    def test_re_enable_past_due_schedule_runs_immediately(self, tmp_path):
        store = make_store(tmp_path)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 60})
        store.update_schedule(schedule.schedule_id, {"enabled": False})
        # Force next_run into the past, then re-enable.
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        store.update_schedule(schedule.schedule_id, {"next_run_at": past})
        updated = store.update_schedule(schedule.schedule_id, {"enabled": True})
        assert updated.enabled is True
        assert updated.next_run_at <= datetime.now(timezone.utc)

    def test_persistence_round_trip(self, tmp_path):
        store = make_store(tmp_path)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60})
        reloaded = make_store(tmp_path)
        schedules = reloaded.list_schedules()
        assert len(schedules) == 1
        assert schedules[0].name == "n"
        assert reloaded._file.exists()

    def test_corrupt_file_is_tolerated(self, tmp_path):
        directory = tmp_path / "schedules"
        directory.mkdir(parents=True)
        (directory / "schedules.json").write_text("{not json", encoding="utf-8")
        store = ScheduleStore(data_dir=str(directory))
        assert store.list_schedules() == []

    def test_malformed_entry_is_skipped(self, tmp_path):
        directory = tmp_path / "schedules"
        directory.mkdir(parents=True)
        payload = {"schedules": [{"no_created_at": True}, "junk",
                                 {"name": "ok", "prompt": "p", "interval_minutes": 5,
                                  "created_at": _T0.isoformat()}]}
        (directory / "schedules.json").write_text(json.dumps(payload), encoding="utf-8")
        store = ScheduleStore(data_dir=str(directory))
        schedules = store.list_schedules()
        assert len(schedules) == 1
        assert schedules[0].name == "ok"


# ---------------------------------------------------------------------------
# ScheduleScheduler
# ---------------------------------------------------------------------------


class TestSchedulerTick:
    def test_starts_due_schedule(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        store.create_schedule({"name": "n", "prompt": "cafes berlin",
                               "interval_minutes": 60})
        clock.advance(minutes=61)
        run(scheduler.tick())

        assert len(launched) == 1
        queue = scheduler.queue_manager
        assert len(queue.added) == 1
        assert queue.added[0]["prompt"] == "cafes berlin"
        schedule = store.list_schedules()[0]
        assert schedule.last_status == "pending"
        assert schedule.run_count == 1
        assert schedule.last_job_id == launched[0]
        assert schedule.next_run_at == clock.now + timedelta(minutes=60)

    def test_does_not_start_before_due(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60})
        run(scheduler.tick())
        assert launched == []

    def test_skips_disabled_schedule(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60,
                               "enabled": False})
        clock.advance(minutes=61)
        run(scheduler.tick())
        assert launched == []

    def test_no_pile_up_while_run_in_flight(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60})
        clock.advance(minutes=61)
        run(scheduler.tick())
        # Due again while the first job is still pending.
        clock.advance(minutes=61)
        run(scheduler.tick())
        assert len(launched) == 1

    def test_forwards_crawl_options(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, _ = make_scheduler(store, clock)
        store.create_schedule({
            "name": "n", "prompt": "p", "interval_minutes": 60,
            "output_format": "csv", "headless": True, "locale": "en-US",
            "max_results": 25, "track_reviews": False,
            "auto_email_crawl": True, "use_persistent_profile": True,
        })
        clock.advance(minutes=61)
        run(scheduler.tick())
        options = scheduler.queue_manager.added[0]
        assert options == {
            "prompt": "p", "output_format": "csv", "headless": True,
            "locale": "en-US", "max_results": 25, "track_reviews": False,
            "auto_email_crawl": True, "use_persistent_profile": True,
        }


class TestSchedulerReconcile:
    def _run_cycle(self, store, clock, queue, results):
        """Start a schedule, finish its job, and reconcile on the next tick."""
        scheduler, launched = make_scheduler(store, clock, queue)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60})
        clock.advance(minutes=61)
        run(scheduler.tick())
        job_id = launched[0]
        if results is None:
            queue.fail(job_id, "crawl exploded")
        else:
            queue.complete(job_id, results)
        run(scheduler.tick())
        return schedule_of(store), scheduler, launched

    def test_first_run_establishes_baseline_without_openings(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        schedule, _, _ = self._run_cycle(store, clock, queue,
                                         [make_company("A", "https://a.de")])
        assert schedule.last_status == "completed"
        assert schedule.has_baseline is True
        assert schedule.new_openings_count == 0
        assert schedule.last_new_openings == []
        assert schedule.last_results_count == 1
        assert schedule.known_keys == ["domain:a.de"]

    def test_second_run_detects_new_openings(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        self._run_cycle(store, clock, queue, [make_company("A", "https://a.de")])
        # Second run: old company plus one new opening.
        clock.advance(minutes=61)
        schedule, _, _ = self._run_cycle(store, clock, queue,
                                         [make_company("A", "https://a.de"),
                                          make_company("Fresh Cafe", "https://fresh.de")])
        assert schedule.run_count == 2
        assert schedule.new_openings_count == 1
        assert schedule.last_new_openings[0]["name"] == "Fresh Cafe"
        assert schedule.last_new_openings[0]["detected_at"]

    def test_cumulative_baseline_avoids_false_positives(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        self._run_cycle(store, clock, queue, [make_company("A", "https://a.de")])
        # Run 2: crawl finds nothing; the baseline must stay intact.
        clock.advance(minutes=61)
        schedule, _, _ = self._run_cycle(store, clock, queue, [])
        assert schedule.has_baseline is True
        assert schedule.known_keys == ["domain:a.de"]
        assert schedule.new_openings_count == 0
        # Run 3: A returns -> must NOT be reported as new.
        clock.advance(minutes=61)
        schedule, _, _ = self._run_cycle(store, clock, queue,
                                         [make_company("A", "https://a.de")])
        assert schedule.new_openings_count == 0

    def test_failed_run_records_error_and_keeps_baseline(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        self._run_cycle(store, clock, queue, [make_company("A", "https://a.de")])
        clock.advance(minutes=61)
        schedule, _, _ = self._run_cycle(store, clock, queue, None)  # failure
        assert schedule.last_status == "failed"
        assert "crawl exploded" in schedule.last_error
        assert schedule.has_baseline is True
        assert schedule.known_keys == ["domain:a.de"]

    def test_missing_job_is_marked_failed(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        scheduler, launched = make_scheduler(store, clock, queue)
        store.create_schedule({"name": "n", "prompt": "p", "interval_minutes": 60})
        clock.advance(minutes=61)
        run(scheduler.tick())
        del queue.jobs[launched[0]]  # simulate a lost job
        run(scheduler.tick())
        schedule = store.list_schedules()[0]
        assert schedule.last_status == "failed"
        assert "not found" in schedule.last_error

    def test_completed_run_frees_schedule_for_next_run(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        queue = FakeQueue()
        self._run_cycle(store, clock, queue, [make_company("A", "https://a.de")])
        # Third cycle: the schedule is free again and starts a new run.
        clock.advance(minutes=61)
        scheduler, launched = make_scheduler(store, clock, queue)
        run(scheduler.tick())
        assert len(launched) == 1
        schedule = store.list_schedules()[0]
        assert schedule.last_status == "pending"
        assert schedule.run_count == 2


def schedule_of(store) -> CrawlSchedule:
    return store.list_schedules()[0]


class TestTriggerNow:
    def test_manual_run_starts_job_without_shifting_schedule(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 60})
        next_before = schedule.next_run_at
        updated = run(scheduler.trigger_now(schedule.schedule_id))
        assert len(launched) == 1
        assert updated.run_count == 1
        assert updated.last_status == "pending"
        assert updated.next_run_at == next_before

    def test_busy_schedule_raises(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, _ = make_scheduler(store, clock)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 60})
        run(scheduler.trigger_now(schedule.schedule_id))
        with pytest.raises(ScheduleBusyError):
            run(scheduler.trigger_now(schedule.schedule_id))

    def test_unknown_schedule_returns_none(self, tmp_path):
        store = make_store(tmp_path)
        scheduler, _ = make_scheduler(store)
        assert run(scheduler.trigger_now("missing")) is None

    def test_disabled_schedule_can_still_be_triggered_manually(self, tmp_path):
        store = make_store(tmp_path)
        clock = FakeClock()
        scheduler, launched = make_scheduler(store, clock)
        schedule = store.create_schedule({"name": "n", "prompt": "p",
                                          "interval_minutes": 60,
                                          "enabled": False})
        updated = run(scheduler.trigger_now(schedule.schedule_id))
        assert len(launched) == 1
        assert updated.run_count == 1


class TestRunForever:
    def test_stop_ends_the_loop(self, tmp_path):
        store = make_store(tmp_path)
        scheduler, _ = make_scheduler(store)

        async def scenario():
            task = asyncio.create_task(scheduler.run_forever())
            await asyncio.sleep(0.05)
            scheduler.stop()
            await asyncio.wait_for(task, timeout=2)

        run(scenario())


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------


class TestScheduleEndpoints:
    @pytest.fixture()
    def env(self):
        from fastapi.testclient import TestClient
        import core.api.server as server_module
        return TestClient(server_module.app), server_module

    def _create(self, client, **overrides):
        payload = {"name": "Berlin cafes", "prompt": "cafes berlin",
                   "interval_minutes": 1440}
        payload.update(overrides)
        response = client.post("/schedules", json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    def test_create_and_get(self, env):
        client, server_module = env
        created = self._create(client)
        assert created["name"] == "Berlin cafes"
        assert created["interval_minutes"] == 1440
        assert created["last_status"] == "never_run"
        assert created["next_run_at"] is not None

        fetched = client.get(f"/schedules/{created['schedule_id']}")
        assert fetched.status_code == 200
        assert fetched.json()["schedule_id"] == created["schedule_id"]
        server_module.schedule_store.delete_schedule(created["schedule_id"])

    def test_create_validation(self, env):
        client, _ = env
        assert client.post("/schedules", json={"name": "x", "prompt": "p",
                                               "interval_minutes": 1}).status_code == 422
        assert client.post("/schedules", json={"name": "x", "prompt": "",
                                               "interval_minutes": 60}).status_code == 422
        assert client.post("/schedules", json={"name": "x", "prompt": "p"}).status_code == 422

    def test_list(self, env):
        client, server_module = env
        created = self._create(client)
        listing = client.get("/schedules")
        assert listing.status_code == 200
        body = listing.json()
        assert body["total"] >= 1
        assert any(s["schedule_id"] == created["schedule_id"] for s in body["schedules"])
        server_module.schedule_store.delete_schedule(created["schedule_id"])

    def test_get_unknown_returns_404(self, env):
        client, _ = env
        assert client.get("/schedules/does-not-exist").status_code == 404

    def test_update(self, env):
        client, server_module = env
        created = self._create(client)
        response = client.put(f"/schedules/{created['schedule_id']}",
                              json={"name": "Renamed", "enabled": False})
        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "Renamed"
        assert body["enabled"] is False
        server_module.schedule_store.delete_schedule(created["schedule_id"])

    def test_update_unknown_returns_404(self, env):
        client, _ = env
        assert client.put("/schedules/nope", json={"name": "x"}).status_code == 404

    def test_delete(self, env):
        client, _ = env
        created = self._create(client)
        assert client.delete(f"/schedules/{created['schedule_id']}").status_code == 200
        assert client.get(f"/schedules/{created['schedule_id']}").status_code == 404
        assert client.delete(f"/schedules/{created['schedule_id']}").status_code == 404

    def test_run_now_starts_job_and_blocks_second_run(self, env, monkeypatch):
        client, server_module = env
        started: list[str] = []
        monkeypatch.setattr(server_module.schedule_scheduler, "launcher",
                            started.append)
        created = self._create(client)
        schedule_id = created["schedule_id"]

        response = client.post(f"/schedules/{schedule_id}/run")
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["job_id"]
        assert body["status"] == "pending"
        assert len(started) == 1

        # A second manual run while the job is in flight must be rejected.
        assert client.post(f"/schedules/{schedule_id}/run").status_code == 409

        # Clean up: cancel the in-flight job and remove the schedule.
        queue = server_module.queue_manager
        job = run(queue.get_crawl_job(body["job_id"]))
        if job is not None:
            run(queue.cancel_job(job.job_id))
        server_module.schedule_store.delete_schedule(schedule_id)

    def test_run_unknown_returns_404(self, env):
        client, _ = env
        assert client.post("/schedules/nope/run").status_code == 404

    def test_new_openings_endpoint(self, env):
        client, server_module = env
        created = self._create(client)
        schedule_id = created["schedule_id"]
        now_iso = datetime.now(timezone.utc).isoformat()
        server_module.schedule_store.update_schedule(schedule_id, {
            "has_baseline": True,
            "known_keys": ["domain:old.de"],
            "new_openings_count": 1,
            "last_run_at": datetime.now(timezone.utc),
            "last_status": "completed",
            "last_new_openings": [{
                "name": "Fresh Cafe", "website": "https://fresh.de",
                "address": "Main Str 1", "category": "Cafe", "rating": "4.8",
                "detected_at": now_iso,
            }],
        })
        response = client.get(f"/schedules/{schedule_id}/new-openings")
        assert response.status_code == 200
        body = response.json()
        assert body["has_baseline"] is True
        assert body["new_openings_count"] == 1
        assert body["new_openings"][0]["name"] == "Fresh Cafe"
        assert body["new_openings"][0]["detected_at"] is not None
        server_module.schedule_store.delete_schedule(schedule_id)

    def test_new_openings_unknown_returns_404(self, env):
        client, _ = env
        assert client.get("/schedules/nope/new-openings").status_code == 404