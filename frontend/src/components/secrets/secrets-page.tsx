"use client";

import { MoreHorizontal, Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { formatTime, type Me } from "@/components/profile/profile-page";
import { AllowedServersDialog } from "@/components/secrets/allowed-servers-dialog";
import { DeleteSecretDialog } from "@/components/secrets/delete-secret-dialog";
import { RotateDialog } from "@/components/secrets/rotate-dialog";
import { SecretDialog } from "@/components/secrets/secret-dialog";
import { UsageDialog } from "@/components/secrets/usage-dialog";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useRefresh } from "@/hooks/use-refresh";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  formatDay,
  listSecrets,
  rotationState,
  type Secret,
  secretScopes,
  todayOf,
  TYPE_LABELS,
} from "@/lib/secrets";
import type { Server } from "@/lib/servers";

type Lists = { me: Me; secrets: Secret[]; groups: ServerGroup[]; servers: Server[] };

const ALL = "all";
const PLATFORM = "platform";

/** The Secrets page: the secrets the person manages, write-only, with one dialog per action. */
export function SecretsPage() {
  const [lists, setLists] = useState<Lists | null>(null);
  const [error, setError] = useState<string | null>(null);
  // `ALL`, `PLATFORM` or a group id.
  const [filter, setFilter] = useState(ALL);
  // `undefined` is closed, `null` is a new secret.
  const [editing, setEditing] = useState<Secret | null | undefined>(undefined);
  const [rotating, setRotating] = useState<Secret | null>(null);
  const [allowing, setAllowing] = useState<Secret | null>(null);
  const [usage, setUsage] = useState<Secret | null>(null);
  const [deleting, setDeleting] = useState<Secret | null>(null);
  // Each foreground read takes a number; an answer is applied only while its read is still the latest.
  const reads = useRef(0);

  const reload = useCallback(() => {
    const read = ++reads.current;
    return Promise.all([
      apiFetch<Me>("/auth/me"),
      listSecrets(),
      apiFetch<ServerGroup[]>("/server-groups"),
      apiFetch<Server[]>("/servers"),
    ]).then(
      ([me, secrets, groups, servers]) => {
        if (read !== reads.current) return;
        setLists({ me, secrets, groups, servers });
        setError(null);
      },
      (e: unknown) => {
        if (read === reads.current) setError(e instanceof ApiError ? e.detail : "error");
      },
    );
  }, []);

  // A background re-read replaces the secrets only if no foreground read started meanwhile, and fails silently.
  const refresh = useCallback(() => {
    const read = reads.current;
    listSecrets(true).then(
      (secrets) => {
        if (reads.current === read) setLists((l) => l && { ...l, secrets });
      },
      () => {},
    );
  }, []);
  const closed =
    editing === undefined && rotating === null && allowing === null && usage === null && deleting === null;
  useRefresh(refresh, closed);

  useEffect(() => {
    void reload();
  }, [reload]);

  function done(close: () => void) {
    return () => {
      close();
      void reload();
    };
  }

  function gone(close: () => void) {
    return () => {
      close();
      void reload().then(() => setError("not_found"));
    };
  }

  const scopes = lists && secretScopes(lists.me.user.platform_role, lists.me.grants, lists.groups);
  const managed = lists && scopes ? lists.groups.filter((g) => scopes.groupIds.includes(g.id)) : [];
  const groups = managed.map((g) => ({ id: g.id, name: g.name }));
  const platform = scopes?.platform ?? false;
  const servers = lists?.servers ?? [];
  const closeEditing = () => setEditing(undefined);
  const closeRotating = () => setRotating(null);
  const closeAllowing = () => setAllowing(null);
  const closeUsage = () => setUsage(null);
  const closeDeleting = () => setDeleting(null);

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      {lists && scopes && !scopes.platform && scopes.groupIds.length === 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>
              <h2>Secrets</h2>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-muted-foreground">
              Secrets are managed by the Owner, and by Admins who hold Manage secrets in a server group. Ask the Owner
              if you need access.
            </p>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>
              <h2>Secrets</h2>
            </CardTitle>
            {lists && (
              <CardAction>
                <Button onClick={() => setEditing(null)}>
                  <Plus aria-hidden />
                  New secret
                </Button>
              </CardAction>
            )}
          </CardHeader>
          {lists && (
            <CardContent className="space-y-4">
              <Select value={filter} onValueChange={setFilter}>
                <SelectTrigger aria-label="Filter by group" className="w-48">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>All groups</SelectItem>
                  {platform && <SelectItem value={PLATFORM}>Platform</SelectItem>}
                  {managed.map((g) => (
                    <SelectItem key={g.id} value={g.id}>
                      {g.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <SecretList
                secrets={lists.secrets}
                filter={filter}
                onEdit={setEditing}
                onRotate={setRotating}
                onAllow={setAllowing}
                onUsage={setUsage}
                onDelete={setDeleting}
              />
            </CardContent>
          )}
        </Card>
      )}
      <SecretDialog
        secret={editing ?? null}
        open={editing !== undefined}
        onOpenChange={(open) => !open && closeEditing()}
        groups={groups}
        platform={platform}
        servers={servers}
        onSaved={done(closeEditing)}
        onGone={gone(closeEditing)}
      />
      <RotateDialog
        secret={rotating}
        open={rotating !== null}
        onOpenChange={(open) => !open && closeRotating()}
        onRotated={done(closeRotating)}
        onGone={gone(closeRotating)}
      />
      <AllowedServersDialog
        secret={allowing}
        servers={servers}
        open={allowing !== null}
        onOpenChange={(open) => !open && closeAllowing()}
        onSaved={done(closeAllowing)}
        onGone={gone(closeAllowing)}
      />
      <UsageDialog
        secret={usage}
        open={usage !== null}
        onOpenChange={(open) => !open && closeUsage()}
        onGone={gone(closeUsage)}
      />
      <DeleteSecretDialog
        secret={deleting}
        open={deleting !== null}
        onOpenChange={(open) => !open && closeDeleting()}
        onDeleted={done(closeDeleting)}
        onGone={gone(closeDeleting)}
      />
    </div>
  );
}

type ListProps = {
  secrets: Secret[];
  filter: string;
  onEdit: (secret: Secret) => void;
  onRotate: (secret: Secret) => void;
  onAllow: (secret: Secret) => void;
  onUsage: (secret: Secret) => void;
  onDelete: (secret: Secret) => void;
};

function SecretList({ secrets, filter, onEdit, onRotate, onAllow, onUsage, onDelete }: ListProps) {
  if (secrets.length === 0) return <p className="text-muted-foreground">No secrets yet.</p>;
  const shown = secrets.filter((s) => filter === ALL || (s.group_id ?? PLATFORM) === filter);
  if (shown.length === 0) return <p className="text-muted-foreground">No secrets in this group.</p>;
  const today = todayOf();
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Group</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Environment variable</TableHead>
            <TableHead>Servers</TableHead>
            <TableHead>Rotation</TableHead>
            <TableHead>Last used</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {shown.map((secret) => (
            <TableRow key={secret.id}>
              <TableCell>
                <div className="font-medium">{secret.name}</div>
                {secret.description && <div className="text-sm text-muted-foreground">{secret.description}</div>}
              </TableCell>
              <TableCell>{secret.group_name ?? "Platform"}</TableCell>
              <TableCell>{TYPE_LABELS[secret.type]}</TableCell>
              <TableCell className="font-mono">{secret.env_var ?? "—"}</TableCell>
              <TableCell>{secret.server_ids.length}</TableCell>
              <TableCell>
                <Rotation rotateBy={secret.rotate_by} today={today} />
              </TableCell>
              <TableCell>{secret.last_used_at ? formatTime(secret.last_used_at) : "Never"}</TableCell>
              <TableCell className="text-right">
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon" aria-label={`Actions for ${secret.name}`}>
                      <MoreHorizontal aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem onSelect={() => onEdit(secret)}>Edit</DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => onRotate(secret)}>Rotate value</DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => onAllow(secret)}>Allowed servers</DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => onUsage(secret)}>Usage log</DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => onDelete(secret)}>Delete</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function Rotation({ rotateBy, today }: { rotateBy: string | null; today: string }) {
  if (rotateBy === null) return "—";
  const state = rotationState(rotateBy, today);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span>{formatDay(rotateBy)}</span>
      {state.kind === "due" && <Badge variant="destructive">Rotation due</Badge>}
      {state.kind === "soon" && (
        <Badge variant="outline">{state.days === 1 ? "Due in 1 day" : `Due in ${state.days} days`}</Badge>
      )}
    </div>
  );
}
