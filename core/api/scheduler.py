"""Scheduled crawls with new-opening detection for the Google Maps Crawler API.

This module provides:
- ``CrawlSchedule``: a persisted schedule that re-runs a crawl prompt on a
  fixed interval (every N minutes).
- ``ScheduleStore``: JSON persistence for schedules (atomic writes, survives
  server restarts and container rebuilds).
- ``ScheduleScheduler``: an asyncio background service that starts due
  schedules as crawl jobs and reconciles their finished jobs.
- Pure helpers for new-opening detection: ``company_key``,
  ``compute_new_openings`` and ``result_keys``.

New-opening detection works against a per-schedule baseline: the first
completed run stores the set of company keys it found; every later run is
compared against that cumulative set and reports companies that were never
seen before. The baseline only grows (so a company that temporarily
disappears from results is not reported as new when it returns), and an
empty run never changes it (a crawl that found nothing must not make every
company look new on the next run).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Statuses used for ``CrawlSchedule.last_status``.
STATUS_NEVER_RUN = "never_run"
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

# Statuses that mean "a crawl for this schedule is still in flight".
IN_FLIGHT_STATUSES = (STATUS_PENDING, STATUS_RUNNING)

# Guard rails for persisted schedule state so the JSON file stays bounded.
MAX_KNOWN_KEYS = 5000
MAX_NEW_OPENINGS = 200


class ScheduleBusyError(Exception):
    """Raised when a schedule already has a crawl in flight."""

    def __init__(self, schedule_id: str) -> None:
        super().__init__(f"Schedule {schedule_id} already has a run in progress")
        self.schedule_id = schedule_id


def utcnow() -> datetime:
    """Return the current time as an timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def default_schedules_dir() -> str:
    """Return the directory where persisted schedules are stored."""
    configured = os.environ.get("SCHEDULES_DATA_DIR", "").strip()
    if configured:
        return configured
    core_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(core_dir, "schedules_data")


def scheduler_tick_seconds() -> int:
    """Return the scheduler loop interval from the environment (default 30s)."""
    raw = os.environ.get("SCHEDULER_TICK_SECONDS", "30").strip()
    try:
        value = int(raw)
    except ValueError:
        return 30
    return max(1, value)


def scheduler_enabled() -> bool:
    """Return whether the background schedule scheduler should run.

    Enabled by default; set ``SCHEDULER_ENABLED`` to ``0``, ``false`` or
    ``no`` to disable it (e.g. for deployments that only run manual jobs).
    """
    return os.environ.get("SCHEDULER_ENABLED", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


# ---------------------------------------------------------------------------
# New-opening detection helpers (pure functions)
# ---------------------------------------------------------------------------


def normalize_domain(website: Optional[str]) -> str:
    """Normalize a website URL to a bare domain for stable comparison.

    Strips the scheme, ``www.`` prefix, port, path, query and fragment.
    Returns an empty string for missing or placeholder values.
    """
    if not website:
        return ""
    value = str(website).strip().lower()
    if value in ("n/a", "na", "none", "-"):
        return ""
    for prefix in ("https://", "http://"):
        if value.startswith(prefix):
            value = value[len(prefix):]
    value = value.split("/", 1)[0]
    value = value.split("?", 1)[0]
    value = value.split("#", 1)[0]
    value = value.split(":", 1)[0]
    if value.startswith("www."):
        value = value[4:]
    value = value.rstrip(".")
    return value


def _normalize_text(value: Optional[str]) -> str:
    """Lowercase and collapse whitespace for stable text comparison."""
    return " ".join(str(value or "").split()).lower()


def company_key(company: Dict[str, Any]) -> Optional[str]:
    """Return a stable identity key for a crawled company.

    The website domain is the primary key; companies without a usable
    website fall back to normalized name + address. Companies without any
    identifying information return ``None`` and are ignored by detection.
    """
    domain = normalize_domain(company.get("website"))
    if domain:
        return f"domain:{domain}"
    name = _normalize_text(company.get("name") or company.get("company_name"))
    address = _normalize_text(company.get("address"))
    if name or address:
        return f"nameaddr:{name}|{address}"
    return None


def summarize_company(company: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the fields shown for a new opening in the API and dashboard."""
    rating = company.get("rating")
    return {
        "name": company.get("name") or company.get("company_name") or "",
        "website": company.get("website") or "",
        "address": company.get("address") or "",
        "category": company.get("category") or "",
        "rating": rating if rating is not None else "",
    }


def result_keys(results: Optional[Iterable[Dict[str, Any]]]) -> List[str]:
    """Return the ordered, unique company keys of a result set."""
    keys: List[str] = []
    seen: set = set()
    for company in results or []:
        key = company_key(company)
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def compute_new_openings(
    results: Optional[Iterable[Dict[str, Any]]],
    known_keys: Optional[Iterable[str]],
) -> List[Dict[str, Any]]:
    """Return the companies of ``results`` that are not in ``known_keys``.

    Duplicates within the result set are reported once (first occurrence
    wins). The order of the results is preserved.
    """
    known = set(known_keys or [])
    seen: set = set()
    openings: List[Dict[str, Any]] = []
    for company in results or []:
        key = company_key(company)
        if not key or key in seen:
            continue
        seen.add(key)
        if key in known:
            continue
        openings.append(summarize_company(company))
    return openings


# ---------------------------------------------------------------------------
# Schedule model
# ---------------------------------------------------------------------------


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


@dataclass
class CrawlSchedule:
    """A scheduled crawl: a prompt that re-runs on a fixed interval."""

    schedule_id: str
    name: str
    prompt: str
    interval_minutes: int
    created_at: datetime
    updated_at: datetime
    output_format: str = "json"
    headless: bool = False
    locale: str = "de-DE"
    max_results: Optional[int] = None
    track_reviews: bool = True
    auto_email_crawl: bool = False
    use_persistent_profile: bool = False
    enabled: bool = True
    last_run_at: Optional[datetime] = None
    next_run_at: Optional[datetime] = None
    last_job_id: Optional[str] = None
    last_status: str = STATUS_NEVER_RUN
    last_error: Optional[str] = None
    run_count: int = 0
    last_results_count: Optional[int] = None
    has_baseline: bool = False
    new_openings_count: int = 0
    known_keys: List[str] = field(default_factory=list)
    last_new_openings: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to a JSON-serializable dictionary."""
        return {
            "schedule_id": self.schedule_id,
            "name": self.name,
            "prompt": self.prompt,
            "interval_minutes": self.interval_minutes,
            "output_format": self.output_format,
            "headless": self.headless,
            "locale": self.locale,
            "max_results": self.max_results,
            "track_reviews": self.track_reviews,
            "auto_email_crawl": self.auto_email_crawl,
            "use_persistent_profile": self.use_persistent_profile,
            "enabled": self.enabled,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "last_job_id": self.last_job_id,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "run_count": self.run_count,
            "last_results_count": self.last_results_count,
            "has_baseline": self.has_baseline,
            "new_openings_count": self.new_openings_count,
            "known_keys": list(self.known_keys),
            "last_new_openings": list(self.last_new_openings),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "CrawlSchedule":
        """Rebuild a schedule from its persisted dictionary representation."""
        created_at = _parse_datetime(raw.get("created_at"))
        if created_at is None:
            raise ValueError("schedule is missing a valid created_at")
        updated_at = _parse_datetime(raw.get("updated_at")) or created_at
        known_keys = raw.get("known_keys") or []
        last_new_openings = raw.get("last_new_openings") or []
        return cls(
            schedule_id=str(raw.get("schedule_id") or uuid.uuid4()),
            name=str(raw.get("name") or ""),
            prompt=str(raw.get("prompt") or ""),
            interval_minutes=int(raw.get("interval_minutes") or 1),
            created_at=created_at,
            updated_at=updated_at,
            output_format=str(raw.get("output_format") or "json"),
            headless=bool(raw.get("headless", False)),
            locale=str(raw.get("locale") or "de-DE"),
            max_results=raw.get("max_results"),
            track_reviews=bool(raw.get("track_reviews", True)),
            auto_email_crawl=bool(raw.get("auto_email_crawl", False)),
            use_persistent_profile=bool(raw.get("use_persistent_profile", False)),
            enabled=bool(raw.get("enabled", True)),
            last_run_at=_parse_datetime(raw.get("last_run_at")),
            next_run_at=_parse_datetime(raw.get("next_run_at")),
            last_job_id=raw.get("last_job_id"),
            last_status=str(raw.get("last_status") or STATUS_NEVER_RUN),
            last_error=raw.get("last_error"),
            run_count=int(raw.get("run_count") or 0),
            last_results_count=raw.get("last_results_count"),
            has_baseline=bool(raw.get("has_baseline", False)),
            new_openings_count=int(raw.get("new_openings_count") or 0),
            known_keys=[str(k) for k in known_keys if k],
            last_new_openings=[o for o in last_new_openings if isinstance(o, dict)],
        )


class ScheduleStore:
    """Persists crawl schedules as a JSON file with atomic writes."""

    def __init__(self, data_dir: Optional[str] = None) -> None:
        self.data_dir = Path(data_dir or default_schedules_dir())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._file = self.data_dir / "schedules.json"
        self._lock = threading.Lock()
        self._schedules: Dict[str, CrawlSchedule] = {}
        self._load()

    # ------------------------------------------------------------------ I/O

    def _load(self) -> None:
        """Restore persisted schedules. Corrupt data is skipped, not fatal."""
        if not self._file.exists():
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.error("Failed to load persisted schedules: %s", e)
            return
        entries = raw.get("schedules") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            logger.error("Persisted schedules file has an unexpected format")
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                schedule = CrawlSchedule.from_dict(entry)
            except Exception as e:
                logger.error("Skipping malformed schedule entry: %s", e)
                continue
            self._schedules[schedule.schedule_id] = schedule
        if self._schedules:
            logger.info("Restored %d crawl schedules from disk", len(self._schedules))

    def _save(self) -> None:
        """Persist all schedules to disk (atomic write). Caller holds the lock."""
        try:
            payload = {
                "version": 1,
                "schedules": [s.to_dict() for s in self._schedules.values()],
            }
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._file)
        except Exception as e:
            logger.error("Failed to persist schedules: %s", e)

    # ------------------------------------------------------------------ CRUD

    def list_schedules(self) -> List[CrawlSchedule]:
        """Return all schedules, oldest first."""
        with self._lock:
            schedules = list(self._schedules.values())
        schedules.sort(key=lambda s: s.created_at)
        return schedules

    def get_schedule(self, schedule_id: str) -> Optional[CrawlSchedule]:
        """Return one schedule by ID, or ``None``."""
        with self._lock:
            return self._schedules.get(schedule_id)

    def create_schedule(self, data: Dict[str, Any]) -> CrawlSchedule:
        """Create a new schedule. The first run happens after one interval."""
        with self._lock:
            now = utcnow()
            interval = int(data.get("interval_minutes") or 1)
            schedule = CrawlSchedule(
                schedule_id=str(uuid.uuid4()),
                name=str(data.get("name") or ""),
                prompt=str(data.get("prompt") or ""),
                interval_minutes=interval,
                created_at=now,
                updated_at=now,
                output_format=str(data.get("output_format") or "json"),
                headless=bool(data.get("headless", False)),
                locale=str(data.get("locale") or "de-DE"),
                max_results=data.get("max_results"),
                track_reviews=bool(data.get("track_reviews", True)),
                auto_email_crawl=bool(data.get("auto_email_crawl", False)),
                use_persistent_profile=bool(data.get("use_persistent_profile", False)),
                enabled=bool(data.get("enabled", True)),
                next_run_at=now + timedelta(minutes=interval),
            )
            self._schedules[schedule.schedule_id] = schedule
            self._save()
            logger.info(
                "Created crawl schedule %s (%s, every %d min)",
                schedule.schedule_id[:8], schedule.name, interval,
            )
            return schedule

    def update_schedule(
        self, schedule_id: str, changes: Dict[str, Any]
    ) -> Optional[CrawlSchedule]:
        """Apply field changes to a schedule and reschedule when needed."""
        with self._lock:
            schedule = self._schedules.get(schedule_id)
            if schedule is None:
                return None
            was_enabled = schedule.enabled
            for key, value in changes.items():
                if key in ("schedule_id", "created_at"):
                    continue
                if not hasattr(schedule, key):
                    continue
                setattr(schedule, key, value)
            now = utcnow()
            # Prompt or interval changes move the next run to now + interval.
            if schedule.enabled and ("interval_minutes" in changes or "prompt" in changes):
                schedule.next_run_at = now + timedelta(minutes=schedule.interval_minutes)
            # Re-enabling a schedule whose next run is due starts it right away.
            if schedule.enabled and not was_enabled:
                if schedule.next_run_at is None or schedule.next_run_at <= now:
                    schedule.next_run_at = now
            schedule.updated_at = now
            self._save()
            return schedule

    def delete_schedule(self, schedule_id: str) -> bool:
        """Delete a schedule. Returns ``True`` when something was deleted."""
        with self._lock:
            if schedule_id not in self._schedules:
                return False
            del self._schedules[schedule_id]
            self._save()
            logger.info("Deleted crawl schedule %s", schedule_id[:8])
            return True


# ---------------------------------------------------------------------------
# Scheduler service
# ---------------------------------------------------------------------------


class ScheduleScheduler:
    """Starts due schedules as crawl jobs and reconciles their results.

    The scheduler is driven by :meth:`tick`, which can be called directly
    (tests, manual runs) or repeatedly from :meth:`run_forever` (the
    FastAPI background task). Each tick:

    1. Reconciles schedules whose last job finished (completed/failed) and
       computes new openings against the stored baseline.
    2. Starts every enabled schedule whose ``next_run_at`` is due, unless a
       crawl for it is still in flight (no pile-up).

    ``queue_manager`` is duck-typed (``add_job`` / ``get_crawl_job``) and
    ``launcher`` is any callable that starts processing of a job ID, so the
    scheduler can be tested with fakes.
    """

    def __init__(
        self,
        store: ScheduleStore,
        queue_manager: Any,
        launcher: Callable[[str], None],
        tick_seconds: int = 30,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.store = store
        self.queue_manager = queue_manager
        self.launcher = launcher
        self.tick_seconds = max(1, tick_seconds)
        self._clock = clock or utcnow
        self._stop_event = asyncio.Event()

    # ------------------------------------------------------------- lifecycle

    async def run_forever(self) -> None:
        """Tick repeatedly until :meth:`stop` is called or the task is cancelled."""
        logger.info("Schedule scheduler started (tick=%ss)", self.tick_seconds)
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Schedule scheduler tick failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.tick_seconds)
            except asyncio.TimeoutError:
                pass
        logger.info("Schedule scheduler stopped")

    def stop(self) -> None:
        """Signal :meth:`run_forever` to stop after the current tick."""
        self._stop_event.set()

    # ------------------------------------------------------------------ tick

    async def tick(self, now: Optional[datetime] = None) -> None:
        """Reconcile finished runs, then start due schedules."""
        now = now or self._clock()
        await self._reconcile_finished(now)
        await self._start_due(now)

    async def _reconcile_finished(self, now: datetime) -> None:
        """Update schedules whose last crawl job reached a terminal state."""
        for schedule in self.store.list_schedules():
            if not schedule.last_job_id:
                continue
            if schedule.last_status not in IN_FLIGHT_STATUSES:
                continue
            job = await self.queue_manager.get_crawl_job(schedule.last_job_id)
            if job is None:
                self.store.update_schedule(schedule.schedule_id, {
                    "last_status": STATUS_FAILED,
                    "last_error": "Last scheduled job was not found",
                })
                continue
            status = getattr(job.status, "value", job.status)
            if status == "completed":
                self._apply_completed_run(schedule, job, now)
            elif status in ("failed", "cancelled"):
                self.store.update_schedule(schedule.schedule_id, {
                    "last_status": STATUS_FAILED,
                    "last_error": job.error or f"Job was {status}",
                })
            # pending/running: nothing to do yet

    def _apply_completed_run(
        self, schedule: CrawlSchedule, job: Any, now: datetime
    ) -> None:
        """Store the outcome of a completed crawl and detect new openings."""
        results = list(job.results or [])
        changes: Dict[str, Any] = {
            "last_status": STATUS_COMPLETED,
            "last_error": None,
            "last_results_count": len(results),
        }
        if results:
            # A non-empty run updates the cumulative baseline for the next
            # comparison: companies seen in any earlier run are never
            # reported as new openings again, even if they temporarily
            # disappear from results.
            openings = (
                [] if not schedule.has_baseline
                else compute_new_openings(results, schedule.known_keys)
            )
            for opening in openings:
                opening["detected_at"] = now.isoformat()
            merged_keys = list(schedule.known_keys)
            seen = set(merged_keys)
            for key in result_keys(results):
                if key not in seen:
                    merged_keys.append(key)
                    seen.add(key)
            if len(merged_keys) > MAX_KNOWN_KEYS:
                merged_keys = merged_keys[-MAX_KNOWN_KEYS:]
            changes["has_baseline"] = True
            changes["known_keys"] = merged_keys
            changes["new_openings_count"] = len(openings)
            changes["last_new_openings"] = openings[:MAX_NEW_OPENINGS]
        # Empty results never touch the baseline: a crawl that found nothing
        # must not make every company look new on the next run.
        self.store.update_schedule(schedule.schedule_id, changes)

    async def _start_due(self, now: datetime) -> None:
        """Start a crawl for every enabled schedule that is due."""
        for schedule in self.store.list_schedules():
            if not schedule.enabled:
                continue
            if schedule.last_status in IN_FLIGHT_STATUSES:
                continue  # do not pile up runs for one schedule
            if schedule.next_run_at is None or schedule.next_run_at > now:
                continue
            await self._start_run(schedule, now, advance_next_run=True)

    async def _start_run(
        self, schedule: CrawlSchedule, now: datetime, advance_next_run: bool
    ) -> CrawlSchedule:
        """Queue a crawl job for a schedule and record the run."""
        job = await self.queue_manager.add_job(
            prompt=schedule.prompt,
            output_format=schedule.output_format,
            headless=schedule.headless,
            locale=schedule.locale,
            max_results=schedule.max_results,
            track_reviews=schedule.track_reviews,
            auto_email_crawl=schedule.auto_email_crawl,
            use_persistent_profile=schedule.use_persistent_profile,
        )
        changes: Dict[str, Any] = {
            "last_run_at": now,
            "last_job_id": job.job_id,
            "last_status": STATUS_PENDING,
            "last_error": None,
            "run_count": schedule.run_count + 1,
        }
        if advance_next_run:
            changes["next_run_at"] = now + timedelta(minutes=schedule.interval_minutes)
        updated = self.store.update_schedule(schedule.schedule_id, changes)
        self.launcher(job.job_id)
        logger.info(
            "Started scheduled crawl for schedule %s (job %s)",
            schedule.schedule_id[:8], job.job_id[:8],
        )
        return updated or schedule

    async def trigger_now(self, schedule_id: str) -> Optional[CrawlSchedule]:
        """Manually start a run for one schedule, ignoring its next-run time.

        Returns the updated schedule, ``None`` when the schedule does not
        exist, and raises :class:`ScheduleBusyError` when a run is in flight.
        The regular next-run time is not shifted by a manual run.
        """
        schedule = self.store.get_schedule(schedule_id)
        if schedule is None:
            return None
        if schedule.last_status in IN_FLIGHT_STATUSES:
            raise ScheduleBusyError(schedule_id)
        return await self._start_run(schedule, self._clock(), advance_next_run=False)