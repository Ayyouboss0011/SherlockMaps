"use client";

import { useState, useEffect, useCallback } from "react";
import { crawlerApi } from "@/lib/api";
import { StatsResponse } from "@/lib/types";
import HeaderNav from "@/components/Shared/HeaderNav";
import LeadScoring from "@/components/Leads/LeadScoring";

export default function LeadsPage() {
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [crawlerOnline, setCrawlerOnline] = useState(false);

  const fetchStatus = useCallback(async () => {
    try {
      const data = await crawlerApi.getStats();
      setStats(data);
      setCrawlerOnline(true);
    } catch {
      setCrawlerOnline(false);
    }
  }, []);

  useEffect(() => {
    fetchStatus();
    const interval = setInterval(fetchStatus, 10000);
    return () => clearInterval(interval);
  }, [fetchStatus]);

  return (
    <div className="min-h-screen bg-background">
      <HeaderNav crawlerOnline={crawlerOnline} stats={stats} />

      <main className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-5 sm:pt-6 pb-[calc(4.5rem+env(safe-area-inset-bottom))] md:pb-6 space-y-5">
        <div>
          <h1 className="text-base font-medium text-foreground">Leads</h1>
          <p className="text-xs text-muted-foreground mt-0.5">
            Score crawled companies by outreach value and analyze review sentiment.
          </p>
        </div>

        <LeadScoring />
      </main>
    </div>
  );
}