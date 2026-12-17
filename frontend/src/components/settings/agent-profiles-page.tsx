"use client";

import { FlaskConical, Pencil, Plus, Trash2, TriangleAlertIcon } from "lucide-react";
import { Fragment, useCallback, useEffect, useState } from "react";
import { AgentProfileDialog } from "@/components/settings/agent-profile-dialog";
import { DeleteAgentProfileDialog } from "@/components/settings/delete-agent-profile-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  type AcpAgents,
  type AgentProfile,
  type AgentProfileTest,
  TEST_REASON_TEXT,
  groupsText,
  limitText,
  readAcpAgents,
} from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { agoText } from "@/lib/checks";

type TestLine = { ok: boolean; text: string } | "testing";

/** The line shown under a profile after its Test: how fast the model called the test tool, or why it did not. */
function testText(result: AgentProfileTest): { ok: boolean; text: string } {
  if (result.ok) return { ok: true, text: `Answered in ${result.ms} ms: the model called the test tool.` };
  return { ok: false, text: TEST_REASON_TEXT[result.reason ?? "error"] ?? TEST_REASON_TEXT.error };
}

function keyText(profile: AgentProfile): string {
  if (!profile.key_set) return "None";
  return profile.key_changed_at ? `Saved, changed ${agoText(profile.key_changed_at, new Date())}` : "Saved";
}

/** What a profile runs with: LiteLLM, or its ACP agent by the agent list's label (its name if the list lacks it). */
function RunsWith({ profile, acp }: { profile: AgentProfile; acp: AcpAgents | null }) {
  if (profile.backend !== "acp") return "LiteLLM";
  const label = acp?.agents.find((a) => a.name === profile.agent)?.label ?? profile.agent;
  return (
    <span className="inline-flex items-center gap-2">
      {label}
      <Badge variant="outline">ACP</Badge>
    </span>
  );
}

/** The Agent profiles tab of Settings: how agents are run, with a Test of each profile's model. */
export function AgentProfilesPage() {
  const [profiles, setProfiles] = useState<AgentProfile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The profile being edited (null for a new one) and the one being deleted: their dialogs read them.
  const [editing, setEditing] = useState<AgentProfile | null | undefined>(undefined);
  const [deleting, setDeleting] = useState<AgentProfile | null>(null);
  const [tests, setTests] = useState<Record<string, TestLine>>({});
  const [acp, setAcp] = useState<AcpAgents | null>(null);

  const reload = useCallback(
    () =>
      apiFetch<AgentProfile[]>("/agent-profiles").then(
        (loaded) => {
          setProfiles(loaded);
          setError(null);
        },
        (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
      ),
    [],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    // Without the agent list, an ACP profile shows its agent's name instead of its label.
    readAcpAgents().then(setAcp, () => setAcp(null));
  }, []);

  function saved() {
    setEditing(undefined);
    void reload();
  }

  function deleted() {
    setDeleting(null);
    void reload();
  }

  async function sendTest(profile: AgentProfile) {
    setTests((t) => ({ ...t, [profile.id]: "testing" }));
    let line: TestLine;
    try {
      line = testText(await apiFetch<AgentProfileTest>(`/agent-profiles/${profile.id}/test`, { method: "POST" }));
    } catch (e) {
      line = { ok: false, text: messageFor(e instanceof ApiError ? e.detail : "error") };
    }
    setTests((t) => ({ ...t, [profile.id]: line }));
  }

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Agent profiles</h2>
          </CardTitle>
          <CardAction>
            <Button onClick={() => setEditing(null)}>
              <Plus aria-hidden />
              New profile
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="space-y-4">
          <Alert className="border-amber text-amber-ink">
            <TriangleAlertIcon aria-hidden />
            <AlertDescription className="text-amber-ink">
              Server data an agent reads is sent to its profile&apos;s provider. Limit each server group to the
              profiles you trust with its data in Server groups.
            </AlertDescription>
          </Alert>
          {profiles?.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No agent profile yet. Nobody can start an agent session until one exists.
            </p>
          )}
          {profiles && profiles.length > 0 && (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Runs with</TableHead>
                    <TableHead>Model</TableHead>
                    <TableHead>Limits</TableHead>
                    <TableHead>Groups</TableHead>
                    <TableHead>Provider key</TableHead>
                    <TableHead>
                      <span className="sr-only">Actions</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {profiles.map((profile) => {
                    const test = tests[profile.id];
                    return (
                      <Fragment key={profile.id}>
                        <TableRow>
                          <TableCell className="font-medium">{profile.name}</TableCell>
                          <TableCell>
                            <RunsWith profile={profile} acp={acp} />
                          </TableCell>
                          <TableCell>
                            <div className="font-mono">{profile.model}</div>
                            {profile.api_base && (
                              <div className="font-mono text-muted-foreground">{profile.api_base}</div>
                            )}
                          </TableCell>
                          <TableCell>{limitText(profile)}</TableCell>
                          <TableCell>{groupsText(profile)}</TableCell>
                          <TableCell>{keyText(profile)}</TableCell>
                          <TableCell className="text-right">
                            {profile.backend !== "acp" && (
                              <Button
                                variant="ghost"
                                size="icon"
                                aria-label={`Test ${profile.name}`}
                                disabled={test === "testing"}
                                onClick={() => void sendTest(profile)}
                              >
                                <FlaskConical aria-hidden />
                              </Button>
                            )}
                            <Button
                              variant="ghost"
                              size="icon"
                              aria-label={`Edit ${profile.name}`}
                              onClick={() => setEditing(profile)}
                            >
                              <Pencil aria-hidden />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              aria-label={`Delete ${profile.name}`}
                              onClick={() => setDeleting(profile)}
                            >
                              <Trash2 aria-hidden />
                            </Button>
                          </TableCell>
                        </TableRow>
                        {test && (
                          <TableRow>
                            <TableCell colSpan={7}>
                              <p
                                aria-live="polite"
                                className={test !== "testing" && !test.ok ? "text-sm text-pink-ink" : "text-sm"}
                              >
                                {test === "testing" ? "Testing…" : test.text}
                              </p>
                            </TableCell>
                          </TableRow>
                        )}
                      </Fragment>
                    );
                  })}
                </TableBody>
              </Table>
              <p className="mt-2 text-sm text-muted-foreground">
                ACP profiles have no Test: the first agent session shows a failure and its reason in the chat.
              </p>
            </div>
          )}
        </CardContent>
      </Card>
      <AgentProfileDialog
        profile={editing ?? null}
        open={editing !== undefined}
        onOpenChange={(open) => !open && setEditing(undefined)}
        onSaved={saved}
      />
      <DeleteAgentProfileDialog
        profile={deleting}
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        onDeleted={deleted}
      />
    </div>
  );
}
