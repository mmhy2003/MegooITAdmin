"use client";

import { useEffect, useState } from "react";
import { PickList } from "@/components/logs/pick-list";
import { Badge } from "@/components/ui/badge";
import { listingText } from "@/lib/auth/messages";
import { type Tone, TONE_CLASSES } from "@/lib/checks";
import { type ListedUnit, MAX_UNITS, narrow, readUnits, type UnitsListing } from "@/lib/logs/listing";

/** An answer, for the server it was read for; none for the server shown yet means it is being read. */
type Read = { serverId: string } & ({ state: "read"; listing: UnitsListing } | { state: "failed" });

const TONES: Partial<Record<ListedUnit["state"], Tone>> = {
  failed: "pink",
  running: "green",
  activating: "amber",
  deactivating: "amber",
  reloading: "amber",
};

/**
 * The Unit field with the server's services under it, each with its description and state. A name that is not listed
 * can still be typed; the dialog checks it as before.
 */
export function UnitPicker({ id, server, unit, onUnit, invalid }: {
  id: string;
  server: { id: string; name: string } | null;
  unit: string;
  onUnit: (unit: string) => void;
  invalid: boolean;
}) {
  const [answer, setAnswer] = useState<Read | null>(null);
  const serverId = server?.id;
  const read = answer !== null && answer.serverId === serverId ? answer : { state: "reading" as const };

  useEffect(() => {
    if (serverId === undefined) return;
    // An answer that comes after another server was chosen is dropped.
    let live = true;
    readUnits(serverId).then(
      (listing) => live && setAnswer({ serverId, state: "read", listing }),
      () => live && setAnswer({ serverId, state: "failed" }),
    );
    return () => {
      live = false;
    };
  }, [serverId]);

  let rows = null;
  let status = null;
  if (server !== null) {
    if (read.state === "reading") {
      status = <p className="text-sm text-muted-foreground">Reading the units of {server.name}…</p>;
    } else if (read.state === "failed") {
      status = <p className="text-sm text-destructive">The units of {server.name} could not be read.</p>;
    } else if (read.listing.status !== "ok") {
      status = (
        <p className="text-sm text-destructive">{listingText(read.listing.status)} You can still type a unit name.</p>
      );
    } else {
      const { units, truncated } = read.listing;
      rows = narrow(units, unit, (u) => [u.unit, u.description]).map((u) => ({
        value: u.unit,
        detail: u.description,
        badge: <Badge variant="outline" className={TONE_CLASSES[TONES[u.state] ?? "muted"]}>{u.state}</Badge>,
      }));
      status = (
        <p className="text-sm text-muted-foreground">
          {truncated
            ? `${rows.length} of the first ${MAX_UNITS.toLocaleString("en-US")}. ${server.name} has more: `
              + "type the name of one that is not listed."
            : `${rows.length} of ${units.length} services`}
        </p>
      );
    }
  }

  return (
    <PickList id={id} label="Unit" placeholder="Every unit" value={unit} onChange={onUnit} invalid={invalid}
      rows={rows} status={status} />
  );
}
