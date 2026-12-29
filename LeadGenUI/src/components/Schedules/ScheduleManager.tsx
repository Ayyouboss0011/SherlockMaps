"use client";

import { useState, useEffect, useCallback } from "react";
import { crawlerApi } from "@/lib/api";
import { Schedule, NewOpening } from "@/lib/types";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

const INTERVAL_PRESETS: { label: string; minutes: number }[] = [
  { label: "Hourly", minutes: 60 },
  { label: "Every 6 h", minutes: 360 },
  { label: "Daily", minutes: 1440 },
  { label: "Weekly", minutes: 10080 },
];

function formatInterval(minutes: number): string {
  if (minutes < 60) return `every ${minutes} min`;
  if (minutes < 1440) {
    const hours = minutes / 60;
    return Number.isInteger(hours) ? `every ${hours} h` : `every ${minutes} min`;
  }
  const days = minutes / 1440;
  if (Number.isInteger(days)) return days === 1 ? "daily" : `every ${days} days`;
  return `every ${minutes} min`;
}

function formatDateTime(value?: string | null): string {
  if (!value) return "—";
  try {
    return new Date(value).toLocaleString();
  } catch {
    return value;
  }
}

const STATUS_STYLES: Record<string, string> = {
  never_run: "bg-muted text-muted-foreground",
  pending: "bg-blue-500/10 text-blue-600",
  running: "bg-blue-500/10 text-blue-600",
  completed: "bg-emerald-500/10 text-emerald-600",
  failed: "bg-red-500/10 text-red-600",
};

function StatusPill({ status }: { status: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium",
        STATUS_STYLES[status] || STATUS_STYLES.never_run
      )}
    >
      {(status === "running" || status === "pending") && (
        <span className="inline-block w-1.5 h-1.5 rounded-full bg-current animate-pulse" />
      )}
      {status.replace("_", " ")}
    </span>
  );
}

function NewOpeningsPanel({ scheduleId }: { scheduleId: string }) {
  const [openings, setOpenings] = useState<NewOpening[] | null>(null);
  const [hasBaseline, setHasBaseline] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await crawlerApi.getScheduleNewOpenings(scheduleId);
        if (cancelled) return;
        setOpenings(data.new_openings);
        setHasBaseline(data.has_baseline);
      } catch (err: any) {
        if (!cancelled) setError(err.message || "Could not load new openings.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [scheduleId]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-2 text-xs text-muted-foreground">
        <span className="inline-block w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
        Loading new openings...
      </div>
    );
  }
  if (error) {
    return <p className="py-2 text-xs text-red-600">{error}</p>;
  }
  if (!hasBaseline) {
    return (
      <p className="py-2 text-xs text-muted-foreground">
        The first run of this schedule only establishes the baseline. New
        openings are reported from the second completed run onwards.
      </p>
    );
  }
  if (!openings || openings.length === 0) {
    return (
      <p className="py-2 text-xs text-muted-foreground">
        No new openings detected in the latest run.
      </p>
    );
  }
  return (
    <ul className="divide-y divide-border/40">
      {openings.map((opening, index) => (
        <li key={`${opening.name}-${index}`} className="py-2 first:pt-0 last:pb-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-foreground">
              {opening.name || "Unknown"}
            </span>
            {opening.category && (
              <Badge variant="secondary" className="text-[10px]">
                {opening.category}
              </Badge>
            )}
            {opening.rating !== undefined && opening.rating !== "" && (
              <span className="text-[10px] text-muted-foreground">
                ★ {opening.rating}
              </span>
            )}
          </div>
          <div className="mt-0.5 space-y-0.5 text-[11px] text-muted-foreground">
            {opening.website && (
              <a
                href={opening.website}
                target="_blank"
                rel="noopener noreferrer"
                className="block truncate text-blue-600 hover:underline"
              >
                {opening.website}
              </a>
            )}
            {opening.address && <span className="block truncate">{opening.address}</span>}
            {opening.detected_at && (
              <span className="block">Detected {formatDateTime(opening.detected_at)}</span>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

function ScheduleCard({
  schedule,
  onChanged,
  onDelete,
  onRunNow,
}: {
  schedule: Schedule;
  onChanged: () => void;
  onDelete: (schedule: Schedule) => void;
  onRunNow: (schedule: Schedule) => void;
}) {
  const [showOpenings, setShowOpenings] = useState(false);
  const [busy, setBusy] = useState(false);
  const inFlight = schedule.last_status === "pending" || schedule.last_status === "running";

  const toggleEnabled = async () => {
    setBusy(true);
    try {
      await crawlerApi.updateSchedule(schedule.schedule_id, {
        enabled: !schedule.enabled,
      });
      onChanged();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="border-border/40">
      <CardContent className="p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-medium text-foreground truncate">
                {schedule.name}
              </h3>
              <StatusPill status={schedule.last_status} />
              {!schedule.enabled && (
                <Badge variant="outline" className="text-[10px]">
                  paused
                </Badge>
              )}
            </div>
            <p className="text-xs text-muted-foreground truncate">
              {schedule.prompt} · {formatInterval(schedule.interval_minutes)}
              {schedule.auto_email_crawl && " · auto email crawl"}
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <Switch
              checked={schedule.enabled}
              onCheckedChange={toggleEnabled}
              disabled={busy}
              aria-label={`Toggle schedule ${schedule.name}`}
            />
            <Button
              size="xs"
              variant="outline"
              disabled={busy || inFlight}
              onClick={() => onRunNow(schedule)}
              title={inFlight ? "A run is already in progress" : "Run this schedule now"}
            >
              Run now
            </Button>
            <Button
              size="xs"
              variant="ghost"
              disabled={busy}
              onClick={() => onDelete(schedule)}
              className="text-red-600 hover:text-red-700 hover:bg-red-500/10"
            >
              Delete
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
          <div>
            <p className="text-muted-foreground">Next run</p>
            <p className="text-foreground font-medium">
              {schedule.enabled && schedule.next_run_at
                ? formatDateTime(schedule.next_run_at)
                : "—"}
            </p>
          </div>
          <div>
            <p className="text-muted-foreground">Last run</p>
            <p className="text-foreground font-medium">
              {formatDateTime(schedule.last_run_at)}
            </p>
          </div>
          <div>
            <p className="text-muted-foreground">Results</p>
            <p className="text-foreground font-medium">
              {schedule.last_results_count ?? "—"}
            </p>
          </div>
          <div>
            <p className="text-muted-foreground">Runs</p>
            <p className="text-foreground font-medium">{schedule.run_count}</p>
          </div>
        </div>

        {schedule.last_status === "failed" && schedule.last_error && (
          <p className="rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
            {schedule.last_error}
          </p>
        )}

        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowOpenings((prev) => !prev)}
            className="text-xs font-medium text-blue-600 hover:underline"
          >
            {showOpenings ? "Hide new openings" : "New openings"}
            {schedule.new_openings_count > 0 && (
              <span className="ml-1.5 inline-flex items-center rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600">
                {schedule.new_openings_count}
              </span>
            )}
          </button>
          {schedule.last_job_id && (
            <span className="text-[10px] text-muted-foreground">
              job {schedule.last_job_id.substring(0, 8)}
            </span>
          )}
        </div>

        {showOpenings && (
          <div className="rounded-lg border border-border/40 bg-muted/30 px-3 py-2">
            <NewOpeningsPanel scheduleId={schedule.schedule_id} />
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export default function ScheduleManager({
  onSchedulesChanged,
}: {
  onSchedulesChanged?: () => void;
}) {
  const [schedules, setSchedules] = useState<Schedule[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  // Create form state
  const [showForm, setShowForm] = useState(false);
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [intervalMinutes, setIntervalMinutes] = useState(1440);
  const [customInterval, setCustomInterval] = useState("");
  const [trackReviews, setTrackReviews] = useState(true);
  const [autoEmailCrawl, setAutoEmailCrawl] = useState(false);
  const [headless, setHeadless] = useState(false);
  const [maxResults, setMaxResults] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");

  const fetchSchedules = useCallback(async () => {
    try {
      const data = await crawlerApi.getSchedules();
      setSchedules(data.schedules);
      setError("");
    } catch (err: any) {
      setError(err.message || "Could not load schedules.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchSchedules();
    const interval = setInterval(fetchSchedules, 15000);
    return () => clearInterval(interval);
  }, [fetchSchedules]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !prompt.trim()) {
      setFormError("Name and search term are required.");
      return;
    }
    const minutes = customInterval
      ? parseInt(customInterval, 10)
      : intervalMinutes;
    if (!minutes || minutes < 5) {
      setFormError("Interval must be at least 5 minutes.");
      return;
    }
    setSubmitting(true);
    setFormError("");
    try {
      await crawlerApi.createSchedule({
        name: name.trim(),
        prompt: prompt.trim(),
        interval_minutes: minutes,
        track_reviews: trackReviews,
        auto_email_crawl: autoEmailCrawl,
        headless,
        max_results: maxResults ? parseInt(maxResults, 10) : undefined,
      });
      setName("");
      setPrompt("");
      setCustomInterval("");
      setMaxResults("");
      setShowForm(false);
      await fetchSchedules();
      onSchedulesChanged?.();
    } catch (err: any) {
      setFormError(err.message || "Schedule could not be created.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (schedule: Schedule) => {
    if (!window.confirm(`Delete schedule "${schedule.name}"?`)) return;
    try {
      await crawlerApi.deleteSchedule(schedule.schedule_id);
      await fetchSchedules();
      onSchedulesChanged?.();
    } catch (err: any) {
      setError(err.message || "Schedule could not be deleted.");
    }
  };

  const handleRunNow = async (schedule: Schedule) => {
    setError("");
    try {
      await crawlerApi.runScheduleNow(schedule.schedule_id);
      await fetchSchedules();
      onSchedulesChanged?.();
    } catch (err: any) {
      setError(err.message || "Run could not be started.");
    }
  };

  return (
    <div className="space-y-4">
      <Card className="border-border/40">
        <CardContent className="p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-medium text-foreground">
                Scheduled Crawls
              </h2>
              <p className="text-xs text-muted-foreground mt-0.5">
                Re-run a search automatically and get notified about new
                openings since the last run.
              </p>
            </div>
            <Button
              size="sm"
              variant={showForm ? "secondary" : "default"}
              onClick={() => setShowForm((prev) => !prev)}
            >
              {showForm ? "Cancel" : "New schedule"}
            </Button>
          </div>

          {showForm && (
            <form onSubmit={handleCreate} className="space-y-3 border-t border-border/40 pt-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="schedule-name" className="text-xs text-muted-foreground">
                    Name
                  </Label>
                  <Input
                    id="schedule-name"
                    type="text"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Berlin cafes"
                    disabled={submitting}
                    className="h-9 text-sm"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="schedule-prompt" className="text-xs text-muted-foreground">
                    Search Term
                  </Label>
                  <Input
                    id="schedule-prompt"
                    type="text"
                    value={prompt}
                    onChange={(e) => setPrompt(e.target.value)}
                    placeholder="e.g. Restaurants Berlin"
                    disabled={submitting}
                    className="h-9 text-sm"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <Label className="text-xs text-muted-foreground">Interval</Label>
                <div className="flex flex-wrap items-center gap-2">
                  {INTERVAL_PRESETS.map((preset) => (
                    <button
                      key={preset.minutes}
                      type="button"
                      onClick={() => {
                        setIntervalMinutes(preset.minutes);
                        setCustomInterval("");
                      }}
                      className={cn(
                        "rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors",
                        !customInterval && intervalMinutes === preset.minutes
                          ? "border-foreground bg-muted text-foreground"
                          : "border-border/40 text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {preset.label}
                    </button>
                  ))}
                  <Input
                    type="number"
                    value={customInterval}
                    onChange={(e) => setCustomInterval(e.target.value)}
                    placeholder="Custom minutes"
                    min={5}
                    disabled={submitting}
                    className="h-8 w-36 text-xs"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border/40 bg-muted/30 px-3 py-2.5">
                  <div className="min-w-0">
                    <p className="text-xs font-medium">Review Collection</p>
                    <p className="text-[11px] text-muted-foreground">
                      Collect ratings for found companies
                    </p>
                  </div>
                  <Switch
                    checked={trackReviews}
                    onCheckedChange={setTrackReviews}
                    disabled={submitting}
                  />
                </div>
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border/40 bg-muted/30 px-3 py-2.5">
                  <div className="min-w-0">
                    <p className="text-xs font-medium">Email Crawling</p>
                    <p className="text-[11px] text-muted-foreground">
                      Extract contact emails after each run
                    </p>
                  </div>
                  <Switch
                    checked={autoEmailCrawl}
                    onCheckedChange={setAutoEmailCrawl}
                    disabled={submitting}
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border/40 px-3 py-2.5">
                  <p className="text-xs font-medium">Headless Mode</p>
                  <Switch
                    checked={headless}
                    onCheckedChange={setHeadless}
                    disabled={submitting}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="schedule-max-results" className="text-xs text-muted-foreground">
                    Max Results
                  </Label>
                  <Input
                    id="schedule-max-results"
                    type="number"
                    value={maxResults}
                    onChange={(e) => setMaxResults(e.target.value)}
                    placeholder="Unlimited"
                    min={1}
                    disabled={submitting}
                    className="h-9 text-sm"
                  />
                </div>
              </div>

              {formError && (
                <p className="rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
                  {formError}
                </p>
              )}

              <div className="flex justify-end">
                <Button type="submit" disabled={submitting} className="h-9 w-full sm:w-auto text-xs">
                  {submitting ? "Creating..." : "Create schedule"}
                </Button>
              </div>
            </form>
          )}
        </CardContent>
      </Card>

      {error && (
        <p className="rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
          {error}
        </p>
      )}

      {loading ? (
        <div className="flex items-center justify-center py-10">
          <span className="inline-block w-5 h-5 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
        </div>
      ) : schedules.length === 0 ? (
        <Card className="border-border/40">
          <CardContent className="p-8 text-center">
            <p className="text-sm text-muted-foreground">
              No scheduled crawls yet. Create one to monitor a search for new
              openings automatically.
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {schedules.map((schedule) => (
            <ScheduleCard
              key={schedule.schedule_id}
              schedule={schedule}
              onChanged={fetchSchedules}
              onDelete={handleDelete}
              onRunNow={handleRunNow}
            />
          ))}
        </div>
      )}
    </div>
  );
}