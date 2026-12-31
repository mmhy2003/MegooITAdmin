import { formatTime } from "@/components/profile/profile-page";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { KbFacts } from "@/lib/kb/api";

/** What the platform knows of a profile's server. The values are server output: plain text, never Markdown. */
export function FactsCard({ facts }: { facts: KbFacts }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h3>Facts</h3>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {facts.out_of_date && (
          <p className="text-amber-ink">
            These facts are more than 3 days old. The server may not be reachable.
          </p>
        )}
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_minmax(0,1fr)]">
          {facts.lines.map(({ label, value }) => (
            <div key={label} className="contents">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="break-words">{value}</dd>
            </div>
          ))}
        </dl>
        <p className="text-xs text-muted-foreground">
          {`As of ${formatTime(facts.at)}. The platform refreshes them by itself.`}
        </p>
      </CardContent>
    </Card>
  );
}
