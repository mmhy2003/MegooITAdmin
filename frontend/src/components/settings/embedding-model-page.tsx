"use client";

import { FlaskConical, Pencil, ScanSearch, TriangleAlertIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { EmbeddingModelDialog } from "@/components/settings/embedding-model-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useListing } from "@/hooks/use-listing";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { agoText } from "@/lib/checks";
import {
  type EmbeddingModelBadge,
  type EmbeddingModelSettings,
  type EmbeddingTestResult,
  badgeOf,
  failureText,
} from "@/lib/embedding-model";
import { clock } from "@/lib/processes/actions";

/** How often the page reads the settings again while entries are being prepared. */
const EVERY_MS = 5_000;

/** The line shown after a Test: how many numbers the model gave for the sample text, or why it gave none. */
function testText(result: EmbeddingTestResult): { ok: boolean; text: string } {
  if (!result.ok) return { ok: false, text: failureText(result.reason ?? "error") };
  return { ok: true, text: `Answered in ${result.ms} ms with ${result.dimensions} numbers.` };
}

function StateBadge({ badge }: { badge: EmbeddingModelBadge }) {
  if (badge === "on") {
    return (
      <Badge variant="outline" className="border-green text-green-ink">
        On
      </Badge>
    );
  }
  if (badge === "failing") {
    return (
      <Badge variant="outline" className="border-pink text-pink-ink">
        Failing
      </Badge>
    );
  }
  return <Badge variant="outline">{badge === "off" ? "Off" : "Not set up"}</Badge>;
}

/** The Embedding model tab of Settings: the model search by meaning needs, how many entries are ready, and its Test. */
export function EmbeddingModelPage() {
  const [settings, setSettings] = useState<EmbeddingModelSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  // Each read takes the next number; only the newest read's answer is shown, so a late one never undoes a save.
  const newest = useRef(0);
  const reload = useCallback((background = false) => {
    const mine = ++newest.current;
    const path = "/embedding-model";
    return (
      background ? apiFetch<EmbeddingModelSettings>(path, { background }) : apiFetch<EmbeddingModelSettings>(path)
    ).then(
      (loaded) => {
        if (mine !== newest.current) return;
        setSettings(loaded);
        setError(null);
      },
      (e: unknown) => {
        if (mine === newest.current) setError(e instanceof ApiError ? e.detail : "error");
      },
    );
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const preparing = settings !== null && settings.enabled && settings.ready < settings.total;
  const readAgain = useCallback(() => reload(true), [reload]);
  useListing(readAgain, preparing, EVERY_MS);

  async function sendTest() {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(testText(await apiFetch<EmbeddingTestResult>("/embedding-model/test", { method: "POST" })));
    } catch (e) {
      setTestResult({ ok: false, text: messageFor(e instanceof ApiError ? e.detail : "error") });
    }
    setTesting(false);
  }

  function saved() {
    setEditing(false);
    setTestResult(null);
    void reload();
  }

  const badge = settings && badgeOf(settings);

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <h2>Embedding model</h2>
            {badge && <StateBadge badge={badge} />}
          </CardTitle>
          {settings && (
            <CardAction>
              {badge === "not_set_up" ? (
                <Button onClick={() => setEditing(true)}>
                  <ScanSearch aria-hidden />
                  Set up
                </Button>
              ) : (
                <Button variant="outline" onClick={() => setEditing(true)}>
                  <Pencil aria-hidden />
                  Edit
                </Button>
              )}
            </CardAction>
          )}
        </CardHeader>
        <CardContent className="space-y-4">
          {settings && badge === "not_set_up" && (
            <p className="text-sm text-muted-foreground">Agents search the knowledge base by words alone.</p>
          )}
          {settings && badge !== "not_set_up" && (
            <>
              <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
                <dt className="text-muted-foreground">Model</dt>
                <dd className="font-mono">{settings.model}</dd>
                <dt className="text-muted-foreground">API base</dt>
                <dd className={settings.api_base ? "font-mono" : undefined}>{settings.api_base ?? "Provider's own"}</dd>
                <dt className="text-muted-foreground">Model key</dt>
                <dd>
                  {!settings.key_set
                    ? "None"
                    : settings.key_changed_at
                      ? `Saved, changed ${agoText(settings.key_changed_at, new Date())}`
                      : "Saved"}
                </dd>
                <dt className="text-muted-foreground">Entries ready</dt>
                <dd>
                  {settings.ready} of {settings.total}
                </dd>
              </dl>
              {badge === "failing" && settings.last_failure !== null && (
                <p className="text-sm text-pink-ink">
                  {failureText(settings.last_failure)}
                  {settings.retry_at !== null && ` Next try at ${clock(settings.retry_at)}.`}
                </p>
              )}
              <Alert className="border-amber text-amber-ink">
                <TriangleAlertIcon aria-hidden />
                <AlertDescription className="text-amber-ink">
                  The text of every knowledge base entry, and every search an agent makes, is sent to this model&apos;s
                  provider, for every server group.
                </AlertDescription>
              </Alert>
              <div className="flex flex-wrap items-center gap-3">
                <Button variant="outline" disabled={testing} onClick={() => void sendTest()}>
                  <FlaskConical aria-hidden />
                  Test
                </Button>
                <p aria-live="polite" className={testResult?.ok === false ? "text-sm text-pink-ink" : "text-sm"}>
                  {testResult?.text}
                </p>
              </div>
            </>
          )}
        </CardContent>
      </Card>
      <EmbeddingModelDialog settings={settings} open={editing} onOpenChange={setEditing} onSaved={saved} />
    </div>
  );
}
