"use client";

import { useState, useEffect, useCallback, useMemo } from "react";
import { crawlerApi } from "@/lib/api";
import { HistoryEntry, EmailTemplate, SmtpSettings, EmailBlacklistEntry, EmailVerificationResult } from "@/lib/types";
import { Card, CardContent } from "@/components/ui/card";
import CollapsibleCard from "@/components/Shared/CollapsibleCard";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

interface Recipient {
  email: string;
  company_name: string;
  company_website: string;
  company_address: string;
}

interface EmailSenderProps {
  onSendStarted: () => void;
  blacklist: EmailBlacklistEntry[];
}

const PREFS_STORAGE_KEY = "leadgen.sendEmails.prefs";

interface SendEmailsPrefs {
  job: string;
  template: string;
  delay: number;
  testMode: boolean;
  verifyBeforeSend: boolean;
}

function loadPrefs(): SendEmailsPrefs | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(PREFS_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as SendEmailsPrefs;
  } catch {
    return null;
  }
}

function savePrefs(prefs: SendEmailsPrefs) {
  try {
    window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Storage unavailable (e.g. private mode) - ignore
  }
}

export default function EmailSender({ onSendStarted, blacklist }: EmailSenderProps) {
  const [jobs, setJobs] = useState<HistoryEntry[]>([]);
  const [templates, setTemplates] = useState<EmailTemplate[]>([]);
  const [smtp, setSmtp] = useState<SmtpSettings | null>(null);
  const [selectedJob, setSelectedJob] = useState<string>("");
  const [selectedTemplate, setSelectedTemplate] = useState<string>("");
  const [delaySeconds, setDelaySeconds] = useState(2);
  const [testMode, setTestMode] = useState(false);
  const [verifyBeforeSend, setVerifyBeforeSend] = useState(false);
  const [recipients, setRecipients] = useState<Recipient[]>([]);
  const [recipientsLoading, setRecipientsLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [verification, setVerification] = useState<EmailVerificationResult[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [hydrated, setHydrated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<{ type: "success" | "error"; text: string } | null>(null);

  const blockedEmails = useMemo(
    () => new Set(blacklist.map((e) => e.email.toLowerCase())),
    [blacklist]
  );
  const blockedRecipients = useMemo(
    () => recipients.filter((r) => blockedEmails.has(r.email.toLowerCase())),
    [recipients, blockedEmails]
  );

  // Lookup table for verification verdicts, keyed by lowercased email.
  const verificationByMail = useMemo(() => {
    const table: Record<string, EmailVerificationResult> = {};
    if (verification) {
      for (const result of verification) {
        table[result.email.toLowerCase()] = result;
      }
    }
    return table;
  }, [verification]);

  const undeliverableCount = useMemo(
    () => (verification ? verification.filter((v) => !v.deliverable).length : 0),
    [verification]
  );

  const load = useCallback(async () => {
    try {
      const [history, templateList, smtpSettings] = await Promise.all([
        crawlerApi.getCrawlHistory(100, 0),
        crawlerApi.getTemplates(),
        crawlerApi.getSmtpSettings(),
      ]);
      const completedJobs = history.jobs.filter((job) => job.status === "completed");
      setJobs(completedJobs);
      setTemplates(templateList);
      setSmtp(smtpSettings);

      // Restore the form configuration from localStorage, keeping only
      // selections that still exist on the server.
      const prefs = loadPrefs();
      const jobExists = prefs && completedJobs.some((job) => job.job_id === prefs.job);
      const templateExists = prefs && templateList.some((t) => t.id === prefs.template);
      const restoredJob = jobExists ? prefs!.job : "";
      const restoredTemplate = templateExists ? prefs!.template : "";
      setSelectedJob(restoredJob);
      setSelectedTemplate(restoredTemplate);
      setDelaySeconds(typeof prefs?.delay === "number" ? prefs.delay : 2);
      setTestMode(Boolean(prefs?.testMode));
      setVerifyBeforeSend(Boolean(prefs?.verifyBeforeSend));
      if (restoredJob) {
        loadRecipients(restoredJob);
      }
    } catch (err: any) {
      setError(err.message || "Could not load jobs or templates.");
    } finally {
      setLoading(false);
      setHydrated(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!hydrated) return;
    savePrefs({
      job: selectedJob,
      template: selectedTemplate,
      delay: delaySeconds,
      testMode,
      verifyBeforeSend,
    });
  }, [hydrated, selectedJob, selectedTemplate, delaySeconds, testMode, verifyBeforeSend]);

  const loadRecipients = async (jobId: string) => {
    if (!jobId) {
      setRecipients([]);
      return;
    }
    setRecipientsLoading(true);
    setError(null);
    try {
      const data = await crawlerApi.getJobRecipients(jobId);
      setRecipients(data);
    } catch (err: any) {
      setError(err.message || "Could not load recipients.");
      setRecipients([]);
    } finally {
      setRecipientsLoading(false);
    }
  };

  const handleJobChange = (jobId: string) => {
    setSelectedJob(jobId);
    setRecipients([]);
    setVerification(null);
    loadRecipients(jobId);
  };

  const handleVerify = async () => {
    if (recipients.length === 0) return;
    setVerifying(true);
    setError(null);
    try {
      const data = await crawlerApi.verifyEmails(recipients.map((r) => r.email));
      setVerification(data.results);
      setMessage({
        type: data.undeliverable > 0 ? "error" : "success",
        text:
          data.undeliverable > 0
            ? `Verification done: ${data.undeliverable} of ${data.total} address(es) are undeliverable or invalid.`
            : `Verification done: ${data.deliverable} of ${data.total} address(es) look deliverable.`,
      });
    } catch (err: any) {
      setError(err.message || "Verification failed.");
    } finally {
      setVerifying(false);
    }
  };

  const handleSend = async () => {
    if (!selectedJob || !selectedTemplate) {
      setError("Please select a job and a template.");
      return;
    }
    if (recipients.length === 0) {
      setError("This job has no email recipients.");
      return;
    }
    setSending(true);
    setError(null);
    setMessage(null);
    try {
      const response = await crawlerApi.sendEmails(
        selectedJob,
        selectedTemplate,
        delaySeconds,
        testMode,
        verifyBeforeSend
      );
      const skipped = response.skipped_blacklisted ?? 0;
      const skipNote =
        skipped > 0 ? ` ${skipped} blacklisted recipient(s) were skipped.` : "";
      setMessage({
        type: "success",
        text: testMode
          ? `Test run started: ${response.total_recipients} personalized emails will be sent to ${smtp?.test_recipient_email || "the test address"}.${skipNote}`
          : `Sending started: ${response.total_recipients} recipients in queue.${skipNote}`,
      });
      onSendStarted();
    } catch (err: any) {
      setError(err.message || "Could not start sending.");
    } finally {
      setSending(false);
    }
  };

  const formatDate = (dateStr?: string) => {
    if (!dateStr) return "-";
    return new Date(dateStr).toLocaleString("en-US");
  };

  if (loading) {
    return (
      <Card className="border-border/40">
        <CardContent className="p-4">
          <div className="flex items-center justify-center py-6">
            <div className="inline-block w-4 h-4 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
            <span className="ml-2 text-xs text-muted-foreground">Loading...</span>
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <CollapsibleCard
      title="Campaign Composer"
      description="Send an email template to all crawled contacts of a completed job."
      storageKey="leadgen.card.sendEmails"
      contentClassName="space-y-4"
    >
        {error && (
          <div className="flex items-center gap-2 rounded-md border border-red-500/20 bg-red-500/5 px-3 py-2 text-xs text-red-600">
            {error}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="send-job" className="text-xs text-muted-foreground">
              Crawl Job
            </Label>
            <select
              id="send-job"
              value={selectedJob}
              onChange={(e) => handleJobChange(e.target.value)}
              className="h-9 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30"
            >
              <option value="" className="bg-background">Select a completed job...</option>
              {jobs.map((job) => (
                <option key={job.job_id} value={job.job_id} className="bg-background">
                  {job.prompt} ({job.results_count ?? 0} results, {formatDate(job.created_at)})
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="send-template" className="text-xs text-muted-foreground">
              Template
            </Label>
            <select
              id="send-template"
              value={selectedTemplate}
              onChange={(e) => setSelectedTemplate(e.target.value)}
              className="h-9 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30"
            >
              <option value="" className="bg-background">Select a template...</option>
              {templates.map((template) => (
                <option key={template.id} value={template.id} className="bg-background">
                  {template.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="send-delay" className="text-xs text-muted-foreground">
              Delay between emails (seconds)
            </Label>
            <Input
              id="send-delay"
              type="number"
              min={0}
              max={60}
              value={delaySeconds}
              onChange={(e) => setDelaySeconds(parseFloat(e.target.value) || 0)}
              className="h-9 text-sm"
            />
          </div>
          <div className="flex items-center gap-2 flex-wrap pt-6">
            <button
              type="button"
              onClick={() => setTestMode(!testMode)}
              className={`
                relative inline-flex h-[22px] w-[42px] shrink-0 cursor-pointer items-center rounded-full transition-colors
                focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2
                ${testMode ? "bg-amber-500" : "bg-gray-300 dark:bg-gray-600"}
              `}
              aria-label="Toggle test run mode"
              aria-checked={testMode}
              role="switch"
            >
              <span
                className={`
                  pointer-events-none inline-block h-[18px] w-[18px] rounded-full bg-white shadow-md
                  transform transition-transform duration-150 ease-in-out
                  ${testMode ? "translate-x-[22px]" : "translate-x-[2px]"}
                `}
              />
            </button>
            <span className={`ml-2 text-xs font-medium select-none ${testMode ? "text-amber-500" : "text-gray-400"}`}>
              {testMode ? "Test run (send all to test email)" : "Real send"}
            </span>
            <button
              type="button"
              onClick={() => setVerifyBeforeSend(!verifyBeforeSend)}
              className={`
                relative inline-flex h-[22px] w-[42px] shrink-0 cursor-pointer items-center rounded-full transition-colors ml-4
                focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2
                ${verifyBeforeSend ? "bg-emerald-500" : "bg-gray-300 dark:bg-gray-600"}
              `}
              aria-label="Toggle verify before sending"
              aria-checked={verifyBeforeSend}
              role="switch"
            >
              <span
                className={`
                  pointer-events-none inline-block h-[18px] w-[18px] rounded-full bg-white shadow-md
                  transform transition-transform duration-150 ease-in-out
                  ${verifyBeforeSend ? "translate-x-[22px]" : "translate-x-[2px]"}
                `}
              />
            </button>
            <span className={`ml-2 text-xs font-medium select-none ${verifyBeforeSend ? "text-emerald-500" : "text-gray-400"}`}>
              Verify before sending
            </span>
          </div>

          {testMode && !smtp?.test_recipient_email?.trim() && (
            <div className="flex items-center gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-600">
              <svg className="w-3.5 h-3.5 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              No test recipient email configured. Add one in Settings &gt; SMTP Settings.
            </div>
          )}
        </div>

        {selectedTemplate && (
          <div className="rounded-lg border border-border/40 bg-muted/30 p-3 space-y-1">
            <p className="text-xs font-medium text-foreground">Template Preview</p>
            {(() => {
              const template = templates.find((t) => t.id === selectedTemplate);
              return template ? (
                <>
                  <p className="text-xs text-muted-foreground">
                    <span className="text-foreground">Subject:</span> {template.subject}
                  </p>
                  <p className="text-xs text-muted-foreground whitespace-pre-wrap line-clamp-3">
                    {template.body}
                  </p>
                </>
              ) : null;
            })()}
          </div>
        )}

        {/* Recipients preview */}
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <p className="text-xs font-medium text-foreground">
              Recipients
              <Badge variant="secondary" className="ml-2 text-xs h-4">
                {recipientsLoading ? "..." : recipients.length}
              </Badge>
              {!recipientsLoading && blockedRecipients.length > 0 && (
                <Badge variant="secondary" className="ml-2 text-xs h-4 bg-red-500/10 text-red-600 border-red-500/20">
                  {blockedRecipients.length} blocked by blacklist
                </Badge>
              )}
              {verification && (
                <Badge
                  variant="secondary"
                  className={`ml-2 text-xs h-4 ${
                    undeliverableCount > 0
                      ? "bg-red-500/10 text-red-600 border-red-500/20"
                      : "bg-emerald-500/10 text-emerald-600 border-emerald-500/20"
                  }`}
                  title="Verification results"
                >
                  {undeliverableCount} undeliverable
                </Badge>
              )}
            </p>
            <Button
              type="button"
              variant="outline"
              size="xs"
              onClick={handleVerify}
              disabled={verifying || recipients.length === 0}
              className="h-6 text-xs gap-1"
            >
              {verifying ? (
                <>
                  <span className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin" />
                  Verifying...
                </>
              ) : (
                <>
                  <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
                  </svg>
                  Verify addresses
                </>
              )}
            </Button>
          </div>

          {selectedJob && recipientsLoading ? (
            <div className="flex items-center justify-center py-4">
              <div className="inline-block w-4 h-4 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
            </div>
          ) : !selectedJob ? (
            <p className="text-xs text-muted-foreground py-2">
              Select a job to preview recipients.
            </p>
          ) : recipients.length === 0 ? (
            <p className="text-xs text-muted-foreground py-2">
              No email addresses found in this job.
            </p>
          ) : (
            <>
              {/* Mobile list */}
              <div className="md:hidden max-h-48 overflow-auto rounded-md border border-border/40 divide-y divide-border/30">
                {recipients.map((recipient, idx) => {
                  const isBlocked = blockedEmails.has(recipient.email.toLowerCase());
                  const verdict = verificationByMail[recipient.email.toLowerCase()];
                  return (
                    <div key={idx} className="p-2.5 flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <p className={`font-mono text-xs break-all ${isBlocked ? "text-muted-foreground line-through" : ""}`}>
                          {recipient.email}
                        </p>
                        <p className="text-xs text-muted-foreground truncate mt-0.5">
                          {recipient.company_name || "-"}
                        </p>
                        {verdict && (
                          <p className="text-xs text-muted-foreground/80 truncate mt-0.5" title={verdict.reason}>
                            {verdict.verdict}: {verdict.reason}
                          </p>
                        )}
                      </div>
                      {isBlocked ? (
                        <Badge variant="secondary" className="shrink-0 text-xs h-5 px-1.5 bg-red-500/10 text-red-600 border-red-500/20">
                          Not sent
                        </Badge>
                      ) : verdict && !verdict.deliverable ? (
                        <Badge variant="secondary" className="shrink-0 text-xs h-5 px-1.5 bg-red-500/10 text-red-600 border-red-500/20">
                          Undeliverable
                        </Badge>
                      ) : verdict?.verdict === "risky" ? (
                        <Badge variant="secondary" className="shrink-0 text-xs h-5 px-1.5 bg-amber-500/10 text-amber-600 border-amber-500/20">
                          Catch-all
                        </Badge>
                      ) : (
                        <Badge variant="secondary" className="shrink-0 text-xs h-5 px-1.5 bg-emerald-500/10 text-emerald-600 border-emerald-500/20">
                          Will be sent
                        </Badge>
                      )}
                    </div>
                  );
                })}
              </div>
              {/* Desktop table */}
              <div className="hidden md:block max-h-48 overflow-auto rounded-md border border-border/40" data-testid="recipients-table">
                <table className="w-full text-xs">
                  <thead className="sticky top-0 bg-card">
                    <tr className="border-b border-border/40">
                      <th className="text-left font-medium text-muted-foreground px-2.5 py-1.5">Email</th>
                      <th className="text-left font-medium text-muted-foreground px-2.5 py-1.5">Company</th>
                      <th className="text-left font-medium text-muted-foreground px-2.5 py-1.5">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recipients.map((recipient, idx) => {
                      const isBlocked = blockedEmails.has(recipient.email.toLowerCase());
                      const verdict = verificationByMail[recipient.email.toLowerCase()];
                      return (
                        <tr key={idx} className="border-b border-border/30 last:border-0">
                          <td className={`px-2.5 py-1.5 font-mono ${isBlocked ? "text-muted-foreground line-through" : "text-muted-foreground"}`}>
                            {recipient.email}
                          </td>
                          <td className="px-2.5 py-1.5">{recipient.company_name || "-"}</td>
                          <td className="px-2.5 py-1.5">
                            {isBlocked ? (
                              <Badge variant="secondary" className="text-xs h-4 px-1.5 bg-red-500/10 text-red-600 border-red-500/20">
                                Not sent
                              </Badge>
                            ) : verdict && !verdict.deliverable ? (
                              <Badge
                                variant="secondary"
                                className="text-xs h-4 px-1.5 bg-red-500/10 text-red-600 border-red-500/20"
                                title={verdict.reason}
                              >
                                Undeliverable
                              </Badge>
                            ) : verdict?.verdict === "risky" ? (
                              <Badge
                                variant="secondary"
                                className="text-xs h-4 px-1.5 bg-amber-500/10 text-amber-600 border-amber-500/20"
                                title={verdict.reason}
                              >
                                Catch-all
                              </Badge>
                            ) : (
                              <Badge variant="secondary" className="text-xs h-4 px-1.5 bg-emerald-500/10 text-emerald-600 border-emerald-500/20">
                                Will be sent
                              </Badge>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>

        {message && (
          <div className={`flex items-center gap-2 rounded-md border px-3 py-2 text-xs ${
            message.type === "success"
              ? "border-emerald-500/20 bg-emerald-500/5 text-emerald-600"
              : "border-red-500/20 bg-red-500/5 text-red-600"
          }`}>
            {message.text}
          </div>
        )}

        <div className="flex justify-end">
          <Button
            type="button"
            onClick={handleSend}
            disabled={sending || !selectedJob || !selectedTemplate || recipients.length === 0 || (testMode && !smtp?.test_recipient_email?.trim())}
            className="h-9 sm:h-8 w-full sm:w-auto text-xs gap-1.5"
          >
            {sending ? (
              <>
                <span className="inline-block w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
                Starting...
              </>
            ) : (
              <>
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 8l7.89 5.26a2 2 0 002.22 0L21 8M5 19h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
                </svg>
                {testMode ? "Start Test Run" : "Send Emails"}
              </>
            )}
          </Button>
        </div>
    </CollapsibleCard>
  );
}
