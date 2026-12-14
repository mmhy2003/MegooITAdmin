import Link from "next/link";
import type { ReactNode } from "react";
import { AlertStateBadge } from "@/components/alerts/alert-state-badge";
import { SeverityBadge } from "@/components/alerts/severity-badge";
import { SendToAssistant } from "@/components/assistant/send-to-assistant";
import { formatTime } from "@/components/profile/profile-page";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type Alert, alertHeadline, ruleSentence } from "@/lib/alerts";

const DASH = "—";

type Props = {
  alerts: Alert[];
  /** Whether to show the Server column (not on a server's own page). */
  showServer?: boolean;
  /** What to show when there are no alerts. */
  children: ReactNode;
};

/** A firing alert as the one piece of evidence a chat is opened with; the API writes its text. */
function alertPiece(alert: Alert) {
  return {
    kind: "alert" as const,
    alertId: alert.id,
    serverId: alert.server_id,
    serverName: alert.server_name,
    label: `Alert: ${alert.rule_name}`,
    text: "",
    lines: 0,
    remoteSessionId: null,
  };
}

/**
 * Alerts as a table, one row per alert, or the empty state when there is none. A firing alert's row ends with "Ask the
 * assistant".
 */
export function AlertRows({ alerts, showServer = true, children }: Props) {
  if (alerts.length === 0) return <>{children}</>;
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Severity</TableHead>
            {showServer && <TableHead>Server</TableHead>}
            <TableHead>What happened</TableHead>
            <TableHead>Rule</TableHead>
            <TableHead>Fired</TableHead>
            <TableHead>Resolved</TableHead>
            <TableHead>State</TableHead>
            <TableHead>
              <span className="sr-only">Assistant</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {alerts.map((alert) => (
            <TableRow key={alert.id} data-alert-id={alert.id}>
              <TableCell>
                <SeverityBadge severity={alert.severity} />
              </TableCell>
              {showServer && (
                <TableCell className="font-medium">
                  <Link href={`/servers/${alert.server_id}?tab=alerts`} className="hover:underline">
                    {alert.server_name}
                  </Link>
                </TableCell>
              )}
              <TableCell>{alertHeadline(alert)}</TableCell>
              <TableCell className="text-muted-foreground">{ruleSentence(alert)}</TableCell>
              <TableCell className="tabular-nums">{formatTime(alert.fired_at)}</TableCell>
              <TableCell className="tabular-nums">
                {alert.resolved_at === null ? DASH : formatTime(alert.resolved_at)}
              </TableCell>
              <TableCell>
                <AlertStateBadge state={alert.state} />
              </TableCell>
              <TableCell>
                {alert.state === "firing" && (
                  <SendToAssistant
                    label="Ask the assistant"
                    size="xs"
                    pieces={() => [alertPiece(alert)]}
                    disabledReason={null}
                  />
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
