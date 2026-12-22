import Link from "next/link";
import { StateBadge } from "@/components/kb/state-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { KbEntry } from "@/lib/kb/api";
import { dateLabel, TYPE_LABELS } from "@/lib/kb/format";

type Props = {
  entries: KbEntry[];
  hasMore: boolean;
  onMore: () => void;
};

/** The Entries tab's table: one row per entry, with its state badges, and Load more while pages remain. */
export function EntryTable({ entries, hasMore, onMore }: Props) {
  if (entries.length === 0) return <p className="text-muted-foreground">No entries match these filters.</p>;
  return (
    <div className="space-y-4">
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Title</TableHead>
              <TableHead>Type</TableHead>
              <TableHead>Group</TableHead>
              <TableHead>Servers</TableHead>
              <TableHead>Tags</TableHead>
              <TableHead>State</TableHead>
              <TableHead>Last verified</TableHead>
              <TableHead>Updated</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {entries.map((entry) => (
              <TableRow key={entry.id}>
                <TableCell className="font-medium">
                  <Link href={`/knowledge-base/${entry.id}`} className="hover:underline">
                    {entry.title}
                  </Link>
                </TableCell>
                <TableCell>{TYPE_LABELS[entry.type]}</TableCell>
                <TableCell>{entry.group_name ?? "Platform"}</TableCell>
                <TableCell>{entry.servers.length > 0 ? entry.servers.map((s) => s.name).join(", ") : "—"}</TableCell>
                <TableCell>
                  <div className="flex flex-wrap gap-1">
                    {entry.tags.map((tag) => (
                      <Badge key={tag} variant="secondary">
                        {tag}
                      </Badge>
                    ))}
                  </div>
                </TableCell>
                <TableCell>
                  <StateBadge entry={entry} />
                </TableCell>
                <TableCell>{entry.last_verified ? dateLabel(entry.last_verified.at) : "—"}</TableCell>
                <TableCell>{dateLabel(entry.updated_at)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {hasMore && (
        <Button variant="outline" onClick={onMore}>
          Load more
        </Button>
      )}
    </div>
  );
}
