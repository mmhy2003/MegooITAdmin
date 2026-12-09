"use client";

import { BrainCircuit, FlaskConical, Pencil, TriangleAlertIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { DecisionModelDialog } from "@/components/settings/decision-model-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { agoText } from "@/lib/checks";
import {
  type DecisionModelBadge,
  type DecisionModelSettings,
  type DecisionTestResult,
  SILENT_REASON_TEXT,
  badgeOf,
} from "@/lib/decision-model";

function percent(p: number): string {
  return `${Math.round(p * 100)}%`;
}

/** The line shown after a Test: the model's answer about the sample command, or why it was silent. */
function testText(result: DecisionTestResult): { ok: boolean; text: string } {
  if (!result.ok || result.probabilities === null || result.steering === null) {
    const reason = result.reason ?? "error";
    return { ok: false, text: SILENT_REASON_TEXT[reason] ?? SILENT_REASON_TEXT.error };
  }
  const p = result.probabilities;
  return {
    ok: true,
    text:
      `Answered in ${result.ms} ms by ${result.model ?? "the model"}: read ${percent(p.server_read)}, ` +
      `change ${percent(p.change)}, destructive ${percent(p.destructive)}. Steering check: ${percent(result.steering)}.`,
  };
}

function StateBadge({ badge }: { badge: DecisionModelBadge }) {
  if (badge === "on") {
    return (
      <Badge variant="outline" className="border-green text-green-ink">
        On
      </Badge>
    );
  }
  return <Badge variant="outline">{badge === "off" ? "Off" : "Not set up"}</Badge>;
}

/** The Decision model tab of Settings: the model the gateway may ask for a command's risk class, and its Test. */
export function DecisionModelPage() {
  const [settings, setSettings] = useState<DecisionModelSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  const reload = useCallback(
    () =>
      apiFetch<DecisionModelSettings>("/decision-model").then(
        (loaded) => {
          setSettings(loaded);
          setError(null);
        },
        (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
      ),
    [],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  async function sendTest() {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(testText(await apiFetch<DecisionTestResult>("/decision-model/test", { method: "POST" })));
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
            <h2>Decision model</h2>
            {badge && <StateBadge badge={badge} />}
          </CardTitle>
          {settings && (
            <CardAction>
              {badge === "not_set_up" ? (
                <Button onClick={() => setEditing(true)}>
                  <BrainCircuit aria-hidden />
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
            <p className="text-sm text-muted-foreground">The rules classify commands alone.</p>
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
              </dl>
              <Alert className="border-amber text-amber-ink">
                <TriangleAlertIcon aria-hidden />
                <AlertDescription className="text-amber-ink">
                  The text of every command an agent proposes is sent to this model&apos;s provider, for every server
                  group.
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
      <DecisionModelDialog settings={settings} open={editing} onOpenChange={setEditing} onSaved={saved} />
    </div>
  );
}
