"use client";

import { useState, useEffect, useCallback, useMemo } from "react";
import { crawlerApi } from "@/lib/api";
import { HistoryEntry, JobLeadsResponse, LeadScore, SentimentBatchResponse } from "@/lib/types";
import { Card, CardContent } from "@/components/ui/card";
import CollapsibleCard from "@/components/Shared/CollapsibleCard";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

const TIER_STYLES: Record<string, { badge: string; bar: string; label: string }> = {
  hot: {
    badge: "bg-emerald-500/10 text-emerald-600 border-emerald-500/20",
    bar: "bg-emerald-500",
    label: "Hot",
  },
  warm: {
    badge: "bg-amber-500/10 text-amber-600 border-amber-500/20",
    bar: "bg-amber-500",
    label: "Warm",
  },
  cold: {
    badge: "bg-muted text-muted-foreground",
    bar: "bg-muted-foreground/40",
    label: "Cold",
  },
};

const LABEL_STYLES: Record<string, string> = {
  positive: "bg-emerald-500/10 text-emerald-600 border-emerald-500/20",
  negative: "bg-red-500/10 text-red-600 border-red-500/20",
  mixed: "bg-amber-500/10 text-amber-600 border-amber-500/20",
  neutral: "bg-muted text-muted-foreground",
};

const COMPONENT_LABELS: Record<string, string> = {
  rating: "Rating",
  review_volume: "Review volume",
  sentiment: "Review sentiment",
  contactability: "Contactability",
};

function ScoreBar({ score, tier }: { score: number; tier: string }) {
  const style = TIER_STYLES[tier] || TIER_STYLES.cold;
  return (
    <div className="flex items-center gap-2 min-w-[7rem]">
      <div className="h-1.5 flex-1 rounded-full bg-muted overflow-hidden">
        <div
          className={`h-full rounded-full ${style.bar}`}
          style={{ width: `${Math.max(0, Math.min(100, score))}%` }}
        />
      </div>
      <span className="text-xs font-medium tabular-nums w-10 text-right">{score.toFixed(1)}</span>
    </div>
  );
}

function LeadRow({ lead, rank }: { lead: LeadScore; rank: number }) {
  const [open, setOpen] = useState(false);
  const style = TIER_STYLES[lead.tier] || TIER_STYLES.cold;
  const sentiment = lead.sentiment || {};

  return (
    <>
      <TableRow
        className="cursor-pointer"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
      >
        <TableCell className="text-xs text-muted-foreground tabular-nums w-8">{rank}</TableCell>
        <TableCell className="font-medium text-xs max-w-[14rem] truncate" title={lead.name}>
          {lead.name}
        </TableCell>
        <TableCell>
          <ScoreBar score={lead.score} tier={lead.tier} />
        </TableCell>
        <TableCell>
          <Badge variant="outline" className={`text-[10px] h-5 ${style.badge}`}>
            {style.label}
          </Badge>
        </TableCell>
        <TableCell className="text-xs text-muted-foreground">
          {lead.components?.rating?.detail || "-"}
        </TableCell>
        <TableCell className="text-xs text-muted-foreground">
          {lead.components?.review_volume?.detail || "-"}
        </TableCell>
        <TableCell>
          <Badge
            variant="outline"
            className={`text-[10px] h-5 ${LABEL_STYLES[sentiment.label] || LABEL_STYLES.neutral}`}
          >
            {sentiment.label || "neutral"}
            {sentiment.average_score != null && ` ${sentiment.average_score >= 0 ? "+" : ""}${sentiment.average_score.toFixed(2)}`}
          </Badge>
        </TableCell>
        <TableCell className="text-xs text-muted-foreground max-w-[10rem] truncate" title={lead.components?.contactability?.detail}>
          {lead.components?.contactability?.detail || "-"}
        </TableCell>
      </TableRow>
      {open && (
        <TableRow className="hover:bg-transparent">
          <TableCell colSpan={8} className="bg-muted/30 py-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <p className="text-[11px] font-medium text-muted-foreground uppercase tracking-wide">
                  Score breakdown
                </p>
                {Object.entries(lead.components || {}).map(([key, comp]) => (
                  <div key={key} className="flex items-center justify-between gap-2 text-xs">
                    <span className="text-muted-foreground">
                      {COMPONENT_LABELS[key] || key}
                      <span className="ml-1 text-[10px] opacity-70">
                        (x{comp.weight})
                      </span>
                    </span>
                    <span className="tabular-nums">
                      {comp.component.toFixed(1)}
                      <span className="ml-1.5 text-[10px] text-muted-foreground">{comp.detail}</span>
                    </span>
                  </div>
                ))}
              </div>
              <div className="space-y-1.5">
                <p className="text-[11px] font-medium text-muted-foreground uppercase tracking-wide">
                  Review sentiment ({sentiment.analyzed ?? 0} of {sentiment.total ?? 0} analyzed)
                </p>
                {(sentiment.top_positive_terms || []).length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {(sentiment.top_positive_terms || []).map((term) => (
                      <Badge key={term} variant="outline" className={`text-[10px] h-5 ${LABEL_STYLES.positive}`}>
                        {term}
                      </Badge>
                    ))}
                  </div>
                )}
                {(sentiment.top_negative_terms || []).length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {(sentiment.top_negative_terms || []).map((term) => (
                      <Badge key={term} variant="outline" className={`text-[10px] h-5 ${LABEL_STYLES.negative}`}>
                        {term}
                      </Badge>
                    ))}
                  </div>
                )}
                {(sentiment.top_positive_terms || []).length === 0 &&
                  (sentiment.top_negative_terms || []).length === 0 && (
                    <p className="text-xs text-muted-foreground">No analyzable review text.</p>
                  )}
              </div>
            </div>
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

export default function LeadScoring() {
  const [jobs, setJobs] = useState<HistoryEntry[]>([]);
  const [selectedJob, setSelectedJob] = useState<string>("");
  const [leads, setLeads] = useState<JobLeadsResponse | null>(null);
  const [loadingJobs, setLoadingJobs] = useState(true);
  const [loadingLeads, setLoadingLeads] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Sentiment tester state
  const [testerText, setTesterText] = useState("");
  const [testerResult, setTesterResult] = useState<SentimentBatchResponse | null>(null);
  const [testerLoading, setTesterLoading] = useState(false);
  const [testerError, setTesterError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const history = await crawlerApi.getCrawlHistory(100, 0);
        if (cancelled) return;
        const completed = history.jobs.filter((job) => job.status === "completed");
        setJobs(completed);
      } catch (err: any) {
        if (!cancelled) setError(err.message || "Could not load jobs.");
      } finally {
        if (!cancelled) setLoadingJobs(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const loadLeads = useCallback(async (jobId: string) => {
    if (!jobId) {
      setLeads(null);
      return;
    }
    setLoadingLeads(true);
    setError(null);
    try {
      const data = await crawlerApi.getJobLeads(jobId, 200, 0);
      setLeads(data);
    } catch (err: any) {
      setError(err.message || "Could not load lead scores.");
      setLeads(null);
    } finally {
      setLoadingLeads(false);
    }
  }, []);

  const handleJobChange = (jobId: string) => {
    setSelectedJob(jobId);
    loadLeads(jobId);
  };

  const tierCounts = useMemo(() => {
    const counts = { hot: 0, warm: 0, cold: 0 };
    for (const lead of leads?.leads || []) {
      if (counts[lead.tier as keyof typeof counts] !== undefined) {
        counts[lead.tier as keyof typeof counts] += 1;
      }
    }
    return counts;
  }, [leads]);

  const runTester = async () => {
    const lines = testerText
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean)
      .slice(0, 200);
    if (lines.length === 0) {
      setTesterError("Enter at least one review text (one per line, max 200).");
      return;
    }
    setTesterLoading(true);
    setTesterError(null);
    try {
      const result = await crawlerApi.analyzeSentiment(lines.map((text) => ({ text })));
      setTesterResult(result);
    } catch (err: any) {
      setTesterError(err.message || "Sentiment analysis failed.");
      setTesterResult(null);
    } finally {
      setTesterLoading(false);
    }
  };

  return (
    <div className="space-y-5">
      <CollapsibleCard
        title="Lead Scoring"
        description="Rank the companies of a completed crawl by outreach value (rating, review volume, review sentiment, contactability)."
        storageKey="leadgen.card.leadScoring"
        contentClassName="space-y-4"
      >
        {error && (
          <div className="flex items-center gap-2 rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
            {error}
          </div>
        )}

        <div className="space-y-1.5">
          <Label htmlFor="leads-job" className="text-xs text-muted-foreground">
            Completed job
          </Label>
          {loadingJobs ? (
            <div className="flex items-center gap-2 py-1.5">
              <div className="inline-block w-4 h-4 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
              <span className="text-sm text-muted-foreground">Loading jobs...</span>
            </div>
          ) : jobs.length === 0 ? (
            <p className="text-sm text-muted-foreground py-1.5">
              No completed crawl jobs yet. Start a crawl on the dashboard first.
            </p>
          ) : (
            <select
              id="leads-job"
              value={selectedJob}
              onChange={(e) => handleJobChange(e.target.value)}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              <option value="" className="bg-background">Select a completed job...</option>
              {jobs.map((job) => (
                <option key={job.job_id} value={job.job_id} className="bg-background">
                  {job.prompt} ({job.results_count ?? 0} results)
                </option>
              ))}
            </select>
          )}
        </div>

        {loadingLeads && (
          <div className="flex items-center gap-2 py-2">
            <div className="inline-block w-4 h-4 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
            <span className="text-sm text-muted-foreground">Scoring leads...</span>
          </div>
        )}

        {leads && !loadingLeads && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="outline" className={TIER_STYLES.hot.badge}>
                {tierCounts.hot} hot
              </Badge>
              <Badge variant="outline" className={TIER_STYLES.warm.badge}>
                {tierCounts.warm} warm
              </Badge>
              <Badge variant="outline" className={TIER_STYLES.cold.badge}>
                {tierCounts.cold} cold
              </Badge>
              <span className="text-xs text-muted-foreground">
                {leads.total} companies scored
              </span>
            </div>

            {leads.leads.length === 0 ? (
              <Card className="border-border/40">
                <CardContent className="py-6 text-center text-sm text-muted-foreground">
                  This job has no companies to score.
                </CardContent>
              </Card>
            ) : (
              <div className="rounded-md border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="w-8">#</TableHead>
                      <TableHead>Company</TableHead>
                      <TableHead>Score</TableHead>
                      <TableHead>Tier</TableHead>
                      <TableHead>Rating</TableHead>
                      <TableHead>Reviews</TableHead>
                      <TableHead>Sentiment</TableHead>
                      <TableHead>Contact</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {leads.leads.map((lead, index) => (
                      <LeadRow key={`${lead.name}-${index}`} lead={lead} rank={index + 1} />
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            <p className="text-[11px] text-muted-foreground">
              Click a row to see the score breakdown and the most influential review terms.
            </p>
          </>
        )}
      </CollapsibleCard>

      <CollapsibleCard
        title="Sentiment Tester"
        description="Analyze arbitrary review texts locally (German and English, deterministic lexicon-based scoring)."
        storageKey="leadgen.card.sentimentTester"
        defaultOpen={false}
        contentClassName="space-y-3"
      >
        {testerError && (
          <div className="flex items-center gap-2 rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
            {testerError}
          </div>
        )}
        <div className="space-y-1.5">
          <Label htmlFor="sentiment-input" className="text-xs text-muted-foreground">
            Review texts (one per line, max 200)
          </Label>
          <Textarea
            id="sentiment-input"
            value={testerText}
            onChange={(e) => setTesterText(e.target.value)}
            placeholder={"Das Essen war ausgezeichnet!\nTerrible service, never coming back."}
            className="min-h-[8rem] font-mono text-xs"
          />
        </div>
        <Button onClick={runTester} disabled={testerLoading} size="sm">
          {testerLoading ? "Analyzing..." : "Analyze sentiment"}
        </Button>

        {testerResult && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <Badge
                variant="outline"
                className={LABEL_STYLES[testerResult.summary.label] || LABEL_STYLES.neutral}
              >
                {testerResult.summary.label}
              </Badge>
              <span>
                {testerResult.summary.analyzed} of {testerResult.summary.total} analyzed
                {testerResult.summary.average_score != null &&
                  ` · average ${testerResult.summary.average_score >= 0 ? "+" : ""}${testerResult.summary.average_score.toFixed(2)}`}
              </span>
            </div>
            <div className="rounded-md border divide-y">
              {testerResult.results.map((result, index) => (
                <div key={index} className="flex items-start gap-2 px-3 py-2 text-xs">
                  <Badge
                    variant="outline"
                    className={`shrink-0 ${LABEL_STYLES[result.label] || LABEL_STYLES.neutral}`}
                  >
                    {result.label}
                  </Badge>
                  <span className="tabular-nums shrink-0 w-12 text-right">
                    {result.score >= 0 ? "+" : ""}
                    {result.score.toFixed(2)}
                  </span>
                  <span className="text-muted-foreground min-w-0 break-words">
                    {testerText.split("\n").map((l) => l.trim()).filter(Boolean)[index] || `Review ${index + 1}`}
                    {(result.positive_terms.length > 0 || result.negative_terms.length > 0) && (
                      <span className="ml-1.5 opacity-70">
                        [{[...result.positive_terms, ...result.negative_terms].slice(0, 4).join(", ")}]
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </CollapsibleCard>
    </div>
  );
}