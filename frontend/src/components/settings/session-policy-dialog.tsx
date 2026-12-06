"use client";

import { useMemo, useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { MAX_RECORDING_DAYS, MIN_RECORDING_DAYS, type SessionHours, type SessionPolicy } from "@/lib/terminal/policy";

type Props = {
  group: ServerGroup | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (group: ServerGroup) => void;
};

/** ISO weekdays, 1 = Monday. */
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((name, i) => ({ name, day: i + 1 }));
const MIN_IDLE = 1;
const MAX_IDLE = 240;

/** The hours a group starts from when the Owner turns them on: weekdays, office hours, in the browser's zone. */
function newHours(): SessionHours {
  return {
    days: [1, 2, 3, 4, 5],
    from: "08:00",
    to: "18:00",
    time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  };
}

/**
 * The Owner sets what a group's remote access requires (a reason, a code, allowed hours and the idle timeout), whether
 * it allows file transfer and, on desktops, the clipboard and a shared drive, and how long the group keeps its
 * recordings.
 */
export function SessionPolicyDialog({ group, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the group, and unmounted when closed, so the form always starts from the saved policy. */}
        {group && <PolicyForm key={group.id} group={group} onSaved={onSaved} />}
      </DialogContent>
    </Dialog>
  );
}

function PolicyForm({ group, onSaved }: { group: ServerGroup; onSaved: (group: ServerGroup) => void }) {
  const saved = group.session_policy;
  const [requireReason, setRequireReason] = useState(saved.require_reason);
  const [requireCode, setRequireCode] = useState(saved.require_second_factor);
  const [fileTransfer, setFileTransfer] = useState(saved.file_transfer);
  const [clipboard, setClipboard] = useState(saved.desktop_clipboard);
  const [drive, setDrive] = useState(saved.desktop_drive);
  const [limited, setLimited] = useState(saved.hours !== null);
  // Kept while the switch is off, so turning it on again brings the same hours back.
  const [hours, setHours] = useState<SessionHours>(saved.hours ?? newHours);
  const [idle, setIdle] = useState(String(saved.idle_minutes));
  const [idleInvalid, setIdleInvalid] = useState(false);
  const [keep, setKeep] = useState(String(saved.recording_days));
  const [keepInvalid, setKeepInvalid] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const zones = useMemo(() => {
    const all = Intl.supportedValuesOf("timeZone");
    return all.includes(hours.time_zone) ? all : [hours.time_zone, ...all];
  }, [hours.time_zone]);

  const idleMinutes = /^\d+$/.test(idle) ? Number(idle) : NaN;
  const recordingDays = /^\d+$/.test(keep) ? Number(keep) : NaN;
  const policy: SessionPolicy = {
    require_reason: requireReason,
    require_second_factor: requireCode,
    hours: limited ? { ...hours, days: [...hours.days].sort((a, b) => a - b) } : null,
    idle_minutes: idleMinutes,
    recording_days: recordingDays,
    file_transfer: fileTransfer,
    desktop_clipboard: clipboard,
    desktop_drive: drive,
  };
  const unchanged = JSON.stringify(policy) === JSON.stringify(saved);

  function toggleDay(day: number) {
    setHours((h) => ({ ...h, days: h.days.includes(day) ? h.days.filter((d) => d !== day) : [...h.days, day] }));
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const badIdle = !(idleMinutes >= MIN_IDLE && idleMinutes <= MAX_IDLE);
    const badKeep = !(recordingDays >= MIN_RECORDING_DAYS && recordingDays <= MAX_RECORDING_DAYS);
    setIdleInvalid(badIdle);
    setKeepInvalid(badKeep);
    if (badIdle || badKeep) return;
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await apiFetch<ServerGroup>(`/server-groups/${group.id}/session-policy`, { method: "PUT", body: policy }),
      );
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Remote access of {group.name}</DialogTitle>
        <DialogDescription>Applies to everyone, the Owner too. Changes apply to new sessions.</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} noValidate className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Switch
              id="policy-reason"
              aria-describedby="policy-reason-hint"
              checked={requireReason}
              onCheckedChange={setRequireReason}
            />
            <Label htmlFor="policy-reason">Require a reason</Label>
          </div>
          <p id="policy-reason-hint" className="text-sm text-muted-foreground">
            Also asked before End, Kill and STOP of a process, Stop and Disable of a unit, and Stop of a container.
          </p>
        </div>
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Switch
              id="policy-code"
              aria-describedby="policy-code-hint"
              checked={requireCode}
              onCheckedChange={setRequireCode}
            />
            <Label htmlFor="policy-code">Require an authenticator code</Label>
          </div>
          <p id="policy-code-hint" className="text-sm text-muted-foreground">
            A code covers this group for 10 minutes in that browser.
          </p>
        </div>
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Switch
              id="policy-files"
              aria-describedby="policy-files-hint"
              checked={fileTransfer}
              onCheckedChange={setFileTransfer}
            />
            <Label htmlFor="policy-files">Allow file transfer</Label>
          </div>
          <p id="policy-files-hint" className="text-sm text-muted-foreground">
            Upload, download, rename, delete and edit in the terminal&apos;s Files panel. Every action is recorded with
            its hash.
          </p>
        </div>
        <div className="space-y-3">
          <h3 className="text-sm font-medium">Desktops</h3>
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Switch
                id="policy-desktop-clipboard"
                aria-describedby="policy-desktop-clipboard-hint"
                checked={clipboard}
                onCheckedChange={setClipboard}
              />
              <Label htmlFor="policy-desktop-clipboard">Clipboard</Label>
            </div>
            <p id="policy-desktop-clipboard-hint" className="text-sm text-muted-foreground">
              Copy and paste text between the browser and desktops. Each use is audited, without its content.
            </p>
          </div>
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Switch
                id="policy-desktop-drive"
                aria-describedby="policy-desktop-drive-hint"
                checked={drive}
                onCheckedChange={setDrive}
              />
              <Label htmlFor="policy-desktop-drive">Shared drive</Label>
            </div>
            <p id="policy-desktop-drive-hint" className="text-sm text-muted-foreground">
              Move files through a drive inside Windows desktops (RDP only). Each file is audited with its SHA-256.
            </p>
          </div>
        </div>
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <Switch
              id="policy-hours"
              aria-describedby="policy-hours-hint"
              checked={limited}
              onCheckedChange={setLimited}
            />
            <Label htmlFor="policy-hours">Limit to allowed hours</Label>
          </div>
          {limited && (
            <>
              <div role="group" aria-label="Days" className="flex flex-wrap gap-1">
                {DAYS.map(({ name, day }) => {
                  const pressed = hours.days.includes(day);
                  return (
                    <Button
                      key={day}
                      type="button"
                      size="sm"
                      variant={pressed ? "default" : "outline"}
                      aria-pressed={pressed}
                      onClick={() => toggleDay(day)}
                    >
                      {name}
                    </Button>
                  );
                })}
              </div>
              <div className="grid gap-4 sm:grid-cols-3">
                <div className="space-y-2">
                  <Label htmlFor="policy-from">From</Label>
                  <Input
                    id="policy-from"
                    type="time"
                    required
                    value={hours.from}
                    onChange={(e) => setHours((h) => ({ ...h, from: e.target.value }))}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="policy-to">To</Label>
                  <Input
                    id="policy-to"
                    type="time"
                    required
                    value={hours.to}
                    onChange={(e) => setHours((h) => ({ ...h, to: e.target.value }))}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="policy-zone">Time zone</Label>
                  <Select value={hours.time_zone} onValueChange={(z) => setHours((h) => ({ ...h, time_zone: z }))}>
                    <SelectTrigger id="policy-zone" aria-label="Time zone" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {zones.map((z) => (
                        <SelectItem key={z} value={z}>
                          {z}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
            </>
          )}
          <p id="policy-hours-hint" className="text-sm text-muted-foreground">
            New sessions open only in these hours. A window that ends before it starts runs overnight, and open
            sessions stay open when the hours end.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="policy-idle">Idle timeout (minutes)</Label>
          <Input
            id="policy-idle"
            type="number"
            min={MIN_IDLE}
            max={MAX_IDLE}
            step={1}
            required
            aria-invalid={idleInvalid}
            aria-describedby="policy-idle-hint"
            value={idle}
            onChange={(e) => setIdle(e.target.value)}
          />
          <p
            id="policy-idle-hint"
            className={idleInvalid ? "text-sm text-destructive" : "text-sm text-muted-foreground"}
          >
            {idleInvalid
              ? "The idle timeout is 1 to 240 minutes."
              : "A session ends when nothing is typed for this long. 1 to 240 minutes."}
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="policy-recording-days">Keep recordings for (days)</Label>
          <Input
            id="policy-recording-days"
            type="number"
            min={MIN_RECORDING_DAYS}
            max={MAX_RECORDING_DAYS}
            step={1}
            required
            aria-invalid={keepInvalid}
            aria-describedby="policy-recording-days-hint"
            value={keep}
            onChange={(e) => setKeep(e.target.value)}
          />
          <p
            id="policy-recording-days-hint"
            className={keepInvalid ? "text-sm text-destructive" : "text-sm text-muted-foreground"}
          >
            {keepInvalid
              ? "Recordings are kept 1 to 3,650 days."
              : "A recording is deleted this long after its session ends. " +
                "Shortening it deletes older recordings within the hour."}
          </p>
        </div>
        <DialogFooter>
          <Button type="submit" disabled={busy || unchanged}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
