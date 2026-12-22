import { Badge as Chip } from "@/components/ui/badge";
import type { KbEntry } from "@/lib/kb/api";
import { type Badge, badgesOf } from "@/lib/kb/format";

const STYLES: Record<Badge, string> = {
  VERIFIED: "border-green text-green-ink",
  "AI-WRITTEN": "border-violet text-violet",
  UNREVIEWED: "border-amber text-amber-ink",
  STALE: "border-amber text-amber-ink",
};

/** An entry's state as badges: VERIFIED, AI-WRITTEN, UNREVIEWED and STALE. */
export function StateBadge({ entry }: { entry: Pick<KbEntry, "type" | "state" | "stale"> }) {
  return (
    <span className="inline-flex flex-wrap gap-1">
      {badgesOf(entry).map((badge) => (
        <Chip key={badge} variant="outline" className={STYLES[badge]}>
          {badge}
        </Chip>
      ))}
    </span>
  );
}
