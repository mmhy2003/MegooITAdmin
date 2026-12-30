import Link from "next/link";
import type { KbWorked } from "@/lib/kb/api";
import { dateLabel } from "@/lib/kb/format";

/** The sessions in which a resolution worked, each with its evidence as plain text: an agent wrote it. */
export function WorkedList({ worked }: { worked: KbWorked[] }) {
  return (
    <section className="space-y-2">
      <h3 className="text-base font-semibold">
        {worked.length === 1 ? "Worked once" : `Worked ${worked.length} times`}
      </h3>
      <ul className="divide-y rounded-md border text-sm">
        {worked.map((session, i) => (
          <li key={i} className="space-y-1 p-3">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
              <span>{dateLabel(session.at)}</span>
              {session.server !== null && <span>{session.server}</span>}
              <span>{`version ${session.version}`}</span>
              {session.agent_session_id !== null && (
                <Link
                  href={`/assistant?session=${session.agent_session_id}`}
                  className="text-cyan-ink underline underline-offset-4"
                >
                  Open the chat
                </Link>
              )}
            </div>
            <p className="break-words whitespace-pre-wrap">{session.evidence}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
