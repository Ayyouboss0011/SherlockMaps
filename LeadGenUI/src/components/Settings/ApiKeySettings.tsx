"use client";

import { useCallback, useEffect, useState } from "react";
import { crawlerApi, getApiKey, getApiUrl, setApiKey } from "@/lib/api";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

type ServerAuthState = "unknown" | "required" | "open";

/**
 * API key configuration for the crawler REST API.
 *
 * The key is stored only in this browser's localStorage and sent as the
 * `X-API-Key` header with every request. The server enables authentication
 * when `SHERLOCK_API_KEY` is set (see docs/configuration.md).
 */
export default function ApiKeySettings() {
  const [apiKey, setApiKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [serverAuth, setServerAuth] = useState<ServerAuthState>("unknown");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  const showMessage = useCallback(
    (type: "success" | "error", text: string) => {
      setMessage({ type, text });
      window.setTimeout(() => setMessage(null), 6000);
    },
    []
  );

  // Load the stored key after mount (localStorage is browser-only, so this
  // keeps server-rendered markup identical for every visitor).
  useEffect(() => {
    setApiKeyInput(getApiKey());
  }, []);

  // Detect whether the server requires a key by probing a protected endpoint
  // without credentials: 401 => auth enabled, 2xx => no key required.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const response = await fetch(`${getApiUrl()}/status`);
        if (cancelled) return;
        if (response.status === 401) {
          setServerAuth("required");
        } else if (response.ok) {
          setServerAuth("open");
        } else {
          setServerAuth("unknown");
        }
      } catch {
        if (!cancelled) setServerAuth("unknown");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const handleSave = () => {
    setApiKey(apiKey);
    if (apiKey.trim()) {
      showMessage(
        "success",
        "API key saved. It is sent as the X-API-Key header with every request."
      );
    } else {
      showMessage("success", "API key removed from this browser.");
    }
  };

  const handleClear = () => {
    setApiKeyInput("");
    setApiKey("");
    showMessage("success", "API key removed from this browser.");
  };

  const handleTest = async () => {
    setBusy(true);
    setMessage(null);
    // Test the key that is currently in the input (saved first so the shared
    // API client picks it up).
    setApiKey(apiKey);
    try {
      await crawlerApi.getStatus();
      showMessage("success", "Connection OK - the API accepted the request.");
    } catch (err) {
      const text = err instanceof Error ? err.message : "Connection failed.";
      if (text.includes("401")) {
        showMessage(
          "error",
          "The API rejected the key (401). Check that it matches SHERLOCK_API_KEY on the server."
        );
      } else {
        showMessage("error", text);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="border-border/40">
      <CardHeader>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <CardTitle className="text-sm font-medium">API Access</CardTitle>
            <CardDescription className="text-xs">
              Optional X-API-Key authentication for the crawler REST API. The key
              is stored only in this browser and sent with every request.
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            {serverAuth === "required" && (
              <Badge variant="default" className="text-xs">
                Auth enabled
              </Badge>
            )}
            {serverAuth === "open" && (
              <Badge variant="secondary" className="text-xs">
                No key required
              </Badge>
            )}
            {serverAuth === "unknown" && (
              <Badge variant="outline" className="text-xs">
                Status unknown
              </Badge>
            )}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="space-y-1.5">
          <Label
            htmlFor="api-key"
            className="text-xs text-muted-foreground"
          >
            API Key
          </Label>
          <div className="flex flex-wrap gap-2">
            <Input
              id="api-key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              onChange={(e) => setApiKeyInput(e.target.value)}
              placeholder={
                serverAuth === "open"
                  ? "Not required by this server"
                  : "Value of SHERLOCK_API_KEY"
              }
              className="h-9 flex-1 min-w-[12rem] text-sm"
              autoComplete="off"
              spellCheck={false}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-9"
              onClick={() => setShowKey((v) => !v)}
            >
              {showKey ? "Hide" : "Show"}
            </Button>
            <Button
              type="button"
              size="sm"
              className="h-9"
              onClick={handleSave}
              disabled={busy}
            >
              Save
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-9"
              onClick={handleTest}
              disabled={busy}
            >
              {busy ? "Testing..." : "Test"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-9"
              onClick={handleClear}
              disabled={busy}
            >
              Clear
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            Set{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-foreground/80">
              SHERLOCK_API_KEY
            </code>{" "}
            on the crawler to enable authentication, then paste the same value
            here. Missing or wrong keys are rejected with 401.
          </p>
        </div>

        {message && (
          <div
            className={`flex items-center gap-2 rounded-md border px-3 py-2 text-xs ${
              message.type === "success"
                ? "border-emerald-500/20 bg-emerald-500/5 text-emerald-600"
                : "border-red-500/20 bg-red-500/5 text-red-600"
            }`}
          >
            {message.text}
          </div>
        )}
      </CardContent>
    </Card>
  );
}