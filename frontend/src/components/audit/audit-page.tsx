"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { formatCost } from "@/components/assistant/conversation";
import { AgentSessionsList } from "@/components/audit/agent-sessions-list";
import { ChainView } from "@/components/audit/chain-view";
import type { ExtraColumn } from "@/components/audit/event-rows";
import { EventTimeline } from "@/components/audit/event-timeline";
import { SessionsList } from "@/components/audit/sessions-list";
import type { Me } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, apiFetch } from "@/lib/api";
import type { AuditEvent } from "@/lib/audit/api";
import type { AuditView } from "@/lib/audit/filters";
import type { Reader } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";
import { cn } from "@/lib/utils";

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

const VIEWS: { view: AuditView; label: string }[] = [
  { view: "timeline", label: "Timeline" },
  { view: "approvals", label: "Approvals" },
  { view: "human", label: "Human activity" },
  { view: "ai", label: "AI activity" },
  { view: "sessions", label: "Sessions" },
];

function seqOf(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}

/** The view the address asks for, if the reader may open it; the Timeline otherwise. */
function viewOf(value: string | null, reader: Reader): AuditView {
  const known = VIEWS.find((v) => v.view === value)?.view ?? "timeline";
  return known === "sessions" && reader.role === null ? "timeline" : known;
}

function count(detail: Record<string, unknown> | null, key: string): number | null {
  const value = detail?.[key];
  return typeof value === "number" ? value : null;
}

/** The AI activity's Cost column: tokens in/out and the cost, when the event's result detail has them. */
const COST: ExtraColumn = {
  title: "Cost",
  cell: (e: AuditEvent) => {
    const input = count(e.result_detail, "input_tokens");
    const output = count(e.result_detail, "output_tokens");
    const cost = count(e.result_detail, "cost_microusd");
    const parts = [
      ...(input !== null || output !== null ? [`${input ?? 0}/${output ?? 0}`] : []),
      ...(cost !== null ? [formatCost(cost)] : []),
    ];
    return parts.length === 0 ? "-" : parts.join(" · ");
  },
};

/** The Sessions view: remote sessions, or agent sessions with `?sessions=agent`. */
function SessionsView({ reader, agent }: { reader: Reader & { role: NonNullable<Reader["role"]> }; agent: boolean }) {
  const router = useRouter();
  return (
    <div className="flex flex-col gap-4">
      <div className="flex gap-2">
        <Button
          type="button"
          size="sm"
          variant={agent ? "outline" : "default"}
          aria-pressed={!agent}
          onClick={() => router.push("/audit?view=sessions")}
        >
          Remote sessions
        </Button>
        <Button
          type="button"
          size="sm"
          variant={agent ? "default" : "outline"}
          aria-pressed={agent}
          onClick={() => router.push("/audit?view=sessions&sessions=agent")}
        >
          Agent sessions
        </Button>
      </div>
      {agent ? <AgentSessionsList /> : <SessionsList role={reader.role} />}
    </div>
  );
}

function ViewBody({ view, reader, agentSessions }: { view: AuditView; reader: Reader; agentSessions: boolean }) {
  switch (view) {
    case "approvals":
      return (
        <Card>
          <CardContent className="text-sm text-muted-foreground">Approvals view</CardContent>
        </Card>
      );
    case "human":
      return (
        <EventTimeline basePath="/audit" baseQuery={{ view }} fixed={{ actor_type: "human" }} reader={reader} />
      );
    case "ai":
      return (
        <EventTimeline
          basePath="/audit"
          baseQuery={{ view }}
          fixed={{ actor_type: "agent" }}
          reader={reader}
          extraColumn={COST}
        />
      );
    case "sessions": {
      const { role } = reader;
      if (role === null) return null;
      return <SessionsView reader={{ ...reader, role }} agent={agentSessions} />;
    }
    default:
      return <EventTimeline basePath="/audit" baseQuery={{ view: "timeline" }} reader={reader} />;
  }
}

/**
 * The Audit page for anyone signed in: the views their role allows, picked by `?view=`. Every view but Sessions reads
 * only the events the reader's scope allows; Sessions is for the Owner and Auditors. `?chain=<seq>` shows that
 * event's chain in place of the view.
 */
export function AuditPage() {
  const router = useRouter();
  const params = useSearchParams();
  const [reader, setReader] = useState<Reader | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<Me>("/auth/me").then(
      (me) => setReader({ role: me.user.platform_role, userId: me.user.id }),
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }, []);

  if (error) return <Alert variant="destructive">{messageFor(error)}</Alert>;
  if (reader === null) return <Skeleton className="h-40 w-full" />;
  const view = viewOf(params.get("view"), reader);
  const chain = seqOf(params.get("chain"));
  const tabs = VIEWS.filter((v) => v.view !== "sessions" || reader.role !== null);
  return (
    <div className="space-y-6">
      <div role="tablist" aria-label="Audit" className="flex gap-1 border-b">
        {tabs.map((tab) => (
          <button
            key={tab.view}
            type="button"
            role="tab"
            aria-selected={tab.view === view}
            className={cn(
              TAB,
              tab.view === view ? "border-ring text-foreground" : "border-transparent text-muted-foreground",
            )}
            onClick={() => router.push(`/audit?view=${tab.view}`)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      {chain !== null ? (
        <ChainView key={chain} seq={chain} reader={reader} />
      ) : (
        <ViewBody view={view} reader={reader} agentSessions={params.get("sessions") === "agent"} />
      )}
    </div>
  );
}
