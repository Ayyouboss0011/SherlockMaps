"use client";

import { useState, useEffect, useCallback } from "react";
import { crawlerApi } from "@/lib/api";
import { StatsResponse, EmailBlacklistEntry } from "@/lib/types";
import HeaderNav from "@/components/Shared/HeaderNav";
import EmailSender from "@/components/Email/EmailSender";
import BlacklistManager from "@/components/Email/BlacklistManager";
import SendHistory from "@/components/Email/SendHistory";

export default function SendEmailPage() {
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [crawlerOnline, setCrawlerOnline] = useState(false);
  const [loading, setLoading] = useState(true);
  const [historyTrigger, setHistoryTrigger] = useState(0);
  const [blacklist, setBlacklist] = useState<EmailBlacklistEntry[]>([]);

  const fetchStatus = useCallback(async () => {
    try {
      const data = await crawlerApi.getStats();
      setStats(data);
      setCrawlerOnline(true);
    } catch {
      setCrawlerOnline(false);
    } finally {
      setLoading(false);
    }
  }, []);

  const fetchBlacklist = useCallback(async () => {
    try {
      const data = await crawlerApi.getBlacklist();
      setBlacklist(data.entries);
    } catch {
      // Blacklist is non-critical; the manager shows its own errors.
    }
  }, []);

  useEffect(() => {
    fetchStatus();
    fetchBlacklist();
    const interval = setInterval(fetchStatus, 10000);
    return () => clearInterval(interval);
  }, [fetchStatus, fetchBlacklist]);

  const handleSendStarted = () => {
    setHistoryTrigger((prev) => prev + 1);
  };

  return (
    <div className="min-h-screen bg-background">
      <HeaderNav crawlerOnline={crawlerOnline} stats={stats} />

      <main className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-5 sm:pt-6 pb-[calc(4.5rem+env(safe-area-inset-bottom))] md:pb-6 space-y-5">
        <div>
          <h1 className="text-base font-medium text-foreground">Send Emails</h1>
          <p className="text-xs text-muted-foreground mt-0.5">
            Send your email templates to the contacts found during crawling.
          </p>
        </div>

        {loading ? (
          <div className="flex items-center justify-center py-16">
            <div className="inline-block w-5 h-5 border-2 border-foreground border-t-transparent rounded-full animate-spin" />
            <span className="ml-2 text-sm text-muted-foreground">Loading...</span>
          </div>
        ) : (
          <>
            <EmailSender onSendStarted={handleSendStarted} blacklist={blacklist} />
            <BlacklistManager blacklist={blacklist} onBlacklistChange={setBlacklist} />
            <SendHistory refreshTrigger={historyTrigger} />
          </>
        )}
      </main>
    </div>
  );
}
