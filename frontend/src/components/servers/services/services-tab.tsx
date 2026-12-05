"use client";

import { Search } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ConfirmDialog } from "@/components/servers/actions/confirm-dialog";
import { UnitDetails } from "@/components/servers/services/unit-details";
import { UnitTable } from "@/components/servers/services/unit-table";
import { Alert } from "@/components/ui/alert";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useListing } from "@/hooks/use-listing";
import { messageFor } from "@/lib/auth/messages";
import { formatBytes } from "@/lib/metrics";
import { clock } from "@/lib/processes/actions";
import type { Server } from "@/lib/servers";
import { sendUnitAction, UNIT_VERB_TEXTS, type UnitVerb } from "@/lib/units/actions";
import { readUnits, type Unit, type UnitsAnswer } from "@/lib/units/listing";
import { unitQueryOf, unitViewFrom, visibleUnits, type UnitSortKey, type UnitView } from "@/lib/units/view";
import { cn } from "@/lib/utils";
import { doneText, listingText } from "@/lib/workloads";

/** Typing waits this long after the last key before the filter goes into the address. */
const DEBOUNCE_MS = 200;

/** The columns whose first click sorts highest first; the others sort A to Z first. */
const HIGHEST_FIRST: ReadonlySet<UnitSortKey> = new Set(["memory", "since"]);

export type ServicesTabProps = {
  server: Server;
  /** Hears the dialog of the tab open and close, so the server page pauses its refresh meanwhile. */
  onDialogChange: (open: boolean) => void;
};

/**
 * A Linux server's Services tab: its systemd units, listed again 5 seconds after each answer while the tab is open and
 * visible. The filter, the stopped-units switch, the sort and the selected unit live in the address, next to
 * `tab=services`. A failed listing keeps the last rows, greyed, with the reason. With Manage services and containers,
 * the row menu and the details panel send a verb to a unit, which a dialog confirms; the line of the last verb sent
 * shows above the table and the units are listed again at once.
 */
export function ServicesTab({ server, onDialogChange }: ServicesTabProps) {
  const router = useRouter();
  const search = useSearchParams().toString();
  const view = useMemo(() => unitViewFrom(new URLSearchParams(search)), [search]);
  const stoppedId = useId();

  const read = useCallback(() => readUnits(server.id), [server.id]);
  const { answer, failed, again } = useListing(read, true);

  // The rows are the last answer that listed units; a later answer that did not, or a failed read, greys them.
  const [kept, setKept] = useState<UnitsAnswer | null>(null);
  if (answer !== null && answer.status === "ok" && answer !== kept) setKept(answer);
  const problem =
    failed !== null
      ? messageFor(failed)
      : answer !== null && answer.status !== "ok"
        ? listingText(answer.status, "units")
        : null;

  // The search filters as it is typed, and goes into the address once typing stops. A search that comes from the
  // address and is not the last one this tab handed on (another link, Back) replaces what the field holds.
  const [text, setText] = useState(view.q);
  const [given, setGiven] = useState(view.q);
  const [sent, setSent] = useState<string | null>(null);
  if (given !== view.q) {
    setGiven(view.q);
    if (view.q !== sent) setText(view.q);
  }
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(view);
  useEffect(() => {
    latest.current = view;
  }, [view]);
  useEffect(
    () => () => {
      if (timer.current !== null) clearTimeout(timer.current);
    },
    [],
  );

  function replace(next: UnitView) {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    setSent(next.q);
    const query = unitQueryOf(next);
    router.replace(`/servers/${server.id}?tab=services` + (query ? `&${query}` : ""));
  }

  function type(value: string) {
    setText(value);
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => replace({ ...latest.current, q: value }), DEBOUNCE_MS);
  }

  function sortBy(key: UnitSortKey) {
    const dir = view.sort === key ? (view.dir === "asc" ? "desc" : "asc") : HIGHEST_FIRST.has(key) ? "desc" : "asc";
    replace({ ...view, q: text, sort: key, dir });
  }

  // The selected unit as the rows list it; once it is gone from them, the panel keeps the last values it saw.
  const listed = view.unit === null ? undefined : kept?.units.find((u) => u.unit === view.unit);
  const [seen, setSeen] = useState<Unit | null>(null);
  if (listed !== undefined && listed !== seen) setSeen(listed);
  const current = listed ?? (seen !== null && seen.unit === view.unit ? seen : undefined);

  // The unit and verb of the dialog; it stays set while the dialog closes, so the dialog keeps its content.
  const [acting, setActing] = useState<{ unit: Unit; verb: UnitVerb } | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  function act(unit: Unit, verb: UnitVerb) {
    setActing({ unit, verb });
    setDialogOpen(true);
    onDialogChange(true);
  }

  function openDialog(open: boolean) {
    setDialogOpen(open);
    onDialogChange(open);
  }

  const shown = useMemo(() => ({ ...view, q: text }), [view, text]);
  const units = useMemo(() => (kept === null ? [] : visibleUnits(kept.units, shown)), [kept, shown]);
  const manage = server.can_manage_services;
  const texts = acting === null ? null : UNIT_VERB_TEXTS[acting.verb];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-56 flex-1">
          <Search aria-hidden className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            aria-label="Filter units"
            placeholder="Filter by name or description"
            className="pl-8"
            value={text}
            onChange={(e) => type(e.target.value)}
          />
        </div>
        <div className="flex items-center gap-2">
          <Switch
            id={stoppedId}
            checked={view.stopped}
            onCheckedChange={(stopped) => replace({ ...view, q: text, stopped })}
          />
          <Label htmlFor={stoppedId}>Show stopped units</Label>
        </div>
        {kept?.read_at && <span className="text-sm text-muted-foreground">Updated {clock(kept.read_at)}</span>}
      </div>
      {kept?.truncated && <p className="text-sm text-muted-foreground">The list is cut at 1,000 units.</p>}
      {problem !== null && <Alert variant="destructive">{problem}</Alert>}
      {done !== null && (
        <p role="status" aria-label="Last action" className="text-sm">
          {done}
        </p>
      )}
      {kept === null ? (
        answer === null && failed === null && <p className="text-sm text-muted-foreground">Reading the units…</p>
      ) : (
        <div className={cn("grid items-start gap-3", current !== undefined && "lg:grid-cols-[1fr_24rem]")}>
          <div className="min-w-0">
            <UnitTable
              units={units}
              view={view}
              selected={view.unit}
              stale={problem !== null}
              canManage={manage}
              canViewLogs={server.can_view_logs}
              serverId={server.id}
              onSort={sortBy}
              onSelect={(unit) => replace({ ...view, q: text, unit: unit.unit })}
              onVerb={act}
            />
          </div>
          {current !== undefined && (
            <UnitDetails
              server={server}
              unit={current}
              gone={listed === undefined}
              canManage={manage}
              onVerb={(verb) => act(current, verb)}
              onClose={() => replace({ ...view, q: text, unit: null })}
            />
          )}
        </div>
      )}
      {acting !== null && texts !== null && (
        <ConfirmDialog
          open={dialogOpen}
          onOpenChange={openDialog}
          title={`${texts.button} ${acting.unit.unit}?`}
          what={texts.what}
          button={texts.button}
          destructive={texts.destructive}
          reasonRequired={(answer?.require_reason ?? false) && texts.needsReason}
          facts={[
            { label: "State", value: acting.unit.state },
            { label: "Starts at boot", value: acting.unit.enabled || "—" },
            { label: "Memory", value: formatBytes(acting.unit.memory_bytes) },
          ]}
          targetName={acting.unit.unit}
          send={(reason) => sendUnitAction(server.id, acting.unit.unit, { verb: acting.verb, reason })}
          onDone={(sentTo) => {
            setDone(doneText(texts.button, sentTo.name, sentTo.at));
            again();
          }}
        />
      )}
    </div>
  );
}

export default ServicesTab;
