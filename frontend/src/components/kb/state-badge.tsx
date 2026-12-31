import { Badge as Chip } from "@/components/ui/badge";
import type { KbEntry } from "@/lib/kb/api";
import { type Badge, badgesOf } from "@/lib/kb/format";

const GOOD = "border-green text-green-ink";
const WARNING = "border-amber text-amber-ink";
const AGENT = "border-violet text-violet";
const PLATFORM = "border-line text-muted-foreground";

function styleOf(badge: Badge): string {
  switch (badge) {
    case "AI-WRITTEN":
      return AGENT;
    case "UNREVIEWED":
    case "STALE":
    case "FACTS OUT OF DATE":
      return WARNING;
    case "MADE BY THE PLATFORM":
      return PLATFORM;
    default: // VERIFIED and WORKED N×
      return GOOD;
  }
}

/** An entry's badges: its state, whether its facts are out of date and how often it worked. */
export function StateBadge({ entry }: { entry: Parameters<typeof badgesOf>[0] }) {
  return (
    <span className="inline-flex flex-wrap gap-1">
      {badgesOf(entry).map((badge) => (
        <Chip key={badge} variant="outline" className={styleOf(badge)}>
          {badge}
        </Chip>
      ))}
    </span>
  );
}

/** Who wrote an entry or a version: the name, after an AI badge for an agent and a PLATFORM one for the platform. */
export function WrittenBy({ by }: { by: Pick<KbEntry, "author_type" | "author_name"> }) {
  return (
    <span className="inline-flex items-center gap-1">
      {by.author_type === "agent" && (
        <Chip variant="outline" className={AGENT}>
          AI
        </Chip>
      )}
      {by.author_type === "platform" && (
        <Chip variant="outline" className={PLATFORM}>
          PLATFORM
        </Chip>
      )}
      {by.author_name}
    </span>
  );
}
