import type { Metadata } from "next";
import { EntryEditor } from "@/components/kb/entry-editor";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/knowledge-base").title };

/** `?from=` names the resolution that a new runbook is made from. */
export default async function NewEntryRoute({
  searchParams,
}: {
  searchParams: Promise<{ from?: string | string[] }>;
}) {
  const { from } = await searchParams;
  return <EntryEditor promoteFrom={typeof from === "string" ? from : undefined} />;
}
