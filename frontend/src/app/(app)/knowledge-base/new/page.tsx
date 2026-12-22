import type { Metadata } from "next";
import { EntryEditor } from "@/components/kb/entry-editor";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/knowledge-base").title };

export default function NewEntryRoute() {
  return <EntryEditor />;
}
