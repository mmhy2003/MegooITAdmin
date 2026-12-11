"use client";

import { Bot, FileText, Gavel, Lock, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { AgentRuleDialog } from "@/components/settings/agent-rule-dialog";
import { AllowlistDialog } from "@/components/settings/allowlist-dialog";
import { ApprovalPolicyDialog } from "@/components/settings/approval-policy-dialog";
import { DeleteGroupDialog } from "@/components/settings/delete-group-dialog";
import { GroupDialog } from "@/components/settings/group-dialog";
import { ProtectedNamesDialog } from "@/components/settings/protected-names-dialog";
import { SessionPolicyDialog } from "@/components/settings/session-policy-dialog";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { ServerGroup, UserRow } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { DEFAULT_POLICY, daysText, type SessionPolicy } from "@/lib/terminal/policy";

/** A policy in a few words, "Reason · Code · Mon–Fri 08:00–18:00 · idle 15 min", or "None" when it is the default. */
function policyText(policy: SessionPolicy): string {
  const parts: string[] = [];
  if (policy.require_reason) parts.push("Reason");
  if (policy.require_second_factor) parts.push("Code");
  if (policy.hours) parts.push(`${daysText(policy.hours.days)} ${policy.hours.from}–${policy.hours.to}`);
  if (policy.file_transfer) parts.push("file transfer");
  if (policy.desktop_clipboard) parts.push("clipboard");
  if (policy.desktop_drive) parts.push("shared drive");
  if (policy.recording_days !== DEFAULT_POLICY.recording_days) parts.push(`recordings ${policy.recording_days} days`);
  if (parts.length === 0 && policy.idle_minutes === DEFAULT_POLICY.idle_minutes) return "None";
  return [...parts, `idle ${policy.idle_minutes} min`].join(" · ");
}

/** How many active people may approve in a group: its Admins and the Owner. */
function approverCount(users: UserRow[], groupId: string): number {
  return users.filter(
    (u) =>
      u.status === "active" &&
      (u.platform_role === "owner" || u.grants.some((g) => g.group_id === groupId && g.role === "admin")),
  ).length;
}

/**
 * The Server groups tab of Settings: every group, how many people hold a role in it, how many servers it holds, its
 * remote access policy, and the Owner's changes.
 */
export function GroupsPage() {
  const [groups, setGroups] = useState<ServerGroup[] | null>(null);
  const [users, setUsers] = useState<UserRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  // `undefined` is closed, `null` is a new group.
  const [editing, setEditing] = useState<ServerGroup | null | undefined>(undefined);
  const [deleting, setDeleting] = useState<ServerGroup | null>(null);
  const [patterns, setPatterns] = useState<ServerGroup | null>(null);
  const [protectedNames, setProtectedNames] = useState<ServerGroup | null>(null);
  const [policy, setPolicy] = useState<ServerGroup | null>(null);
  const [approvals, setApprovals] = useState<ServerGroup | null>(null);
  const [agentRule, setAgentRule] = useState<ServerGroup | null>(null);

  const reload = useCallback(
    () =>
      Promise.all([apiFetch<ServerGroup[]>("/server-groups"), apiFetch<UserRow[]>("/users")]).then(
        ([serverGroups, people]) => {
          setGroups(serverGroups);
          setUsers(people);
          setError(null);
        },
        (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
      ),
    [],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  function saved() {
    setEditing(undefined);
    void reload();
  }

  function policySaved(group: ServerGroup) {
    setPolicy(null);
    setGroups((current) => current && current.map((g) => (g.id === group.id ? group : g)));
  }

  function deleted() {
    setDeleting(null);
    void reload();
  }

  const people = deleting
    ? users.filter((u) => u.grants.some((g) => g.group_id === deleting.id)).map((u) => u.name)
    : [];

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Server groups</h2>
          </CardTitle>
          <CardAction>
            <Button onClick={() => setEditing(null)}>
              <Plus aria-hidden />
              New group
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          {groups && (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Description</TableHead>
                    <TableHead>People</TableHead>
                    <TableHead>Servers</TableHead>
                    <TableHead>Remote access</TableHead>
                    <TableHead>
                      <span className="sr-only">Actions</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {groups.map((group) => (
                    <TableRow key={group.id}>
                      <TableCell className="font-medium">{group.name}</TableCell>
                      <TableCell className="text-muted-foreground">{group.description}</TableCell>
                      <TableCell>{group.member_count ?? 0}</TableCell>
                      <TableCell>{group.server_count}</TableCell>
                      <TableCell className="text-muted-foreground">{policyText(group.session_policy)}</TableCell>
                      <TableCell className="text-right">
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Remote access of ${group.name}`}
                          onClick={() => setPolicy(group)}
                        >
                          <ShieldCheck aria-hidden />
                        </Button>
                        {/* Only the Owner is told who holds a role in a group, and only the Owner sets this. */}
                        {group.member_count !== null && (
                          <>
                            <Button
                              variant="ghost"
                              size="icon"
                              aria-label={`Approvals of ${group.name}`}
                              onClick={() => setApprovals(group)}
                            >
                              <Gavel aria-hidden />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              aria-label={`Agent profiles of ${group.name}`}
                              onClick={() => setAgentRule(group)}
                            >
                              <Bot aria-hidden />
                            </Button>
                          </>
                        )}
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Log files of ${group.name}`}
                          onClick={() => setPatterns(group)}
                        >
                          <FileText aria-hidden />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Protected processes of ${group.name}`}
                          onClick={() => setProtectedNames(group)}
                        >
                          <Lock aria-hidden />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Edit ${group.name}`}
                          onClick={() => setEditing(group)}
                        >
                          <Pencil aria-hidden />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Delete ${group.name}`}
                          onClick={() => setDeleting(group)}
                        >
                          <Trash2 aria-hidden />
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
      <GroupDialog
        group={editing}
        open={editing !== undefined}
        onOpenChange={(open) => !open && setEditing(undefined)}
        onSaved={saved}
      />
      <AllowlistDialog
        group={patterns}
        open={patterns !== null}
        onOpenChange={(open) => !open && setPatterns(null)}
      />
      <ProtectedNamesDialog
        group={protectedNames}
        open={protectedNames !== null}
        onOpenChange={(open) => !open && setProtectedNames(null)}
      />
      <SessionPolicyDialog
        group={policy}
        open={policy !== null}
        onOpenChange={(open) => !open && setPolicy(null)}
        onSaved={policySaved}
      />
      <ApprovalPolicyDialog
        group={approvals}
        approvers={approvals && approverCount(users, approvals.id)}
        open={approvals !== null}
        onOpenChange={(open) => !open && setApprovals(null)}
      />
      <AgentRuleDialog
        group={agentRule}
        open={agentRule !== null}
        onOpenChange={(open) => !open && setAgentRule(null)}
      />
      <DeleteGroupDialog
        group={deleting}
        people={people}
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        onDeleted={deleted}
      />
    </div>
  );
}
