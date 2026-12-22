import type { Metadata } from "next";
import { EntryEditor } from "@/components/kb/entry-editor";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/knowledge-base").title };

export default async function EditEntryRoute({ params }: { params: Promise<{ entryId: string }> }) {
  const { entryId } = await params;
  return <EntryEditor entryId={entryId} />;
}
