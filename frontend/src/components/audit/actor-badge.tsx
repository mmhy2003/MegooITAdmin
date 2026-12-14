import { Badge } from "@/components/ui/badge";
import type { ActorType } from "@/lib/audit/filters";
import { ACTOR_LABELS } from "@/lib/audit/format";

/** The theme has no violet ink: base violet is the one violet text the app uses. */
const STYLES: Record<ActorType, string> = {
  human: "text-cyan-ink border-cyan",
  agent: "text-violet border-violet",
  system: "text-muted-foreground",
};

/** Who acted, as a badge: Human cyan, AI agent violet, System muted. */
export function ActorBadge({ type }: { type: ActorType }) {
  return (
    <Badge variant="outline" className={`uppercase ${STYLES[type]}`}>
      {ACTOR_LABELS[type]}
    </Badge>
  );
}
