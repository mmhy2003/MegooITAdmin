import type { Metadata } from "next";
import { Suspense } from "react";
import { EntryPage } from "@/components/kb/entry-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/knowledge-base").title };

export default async function EntryRoute({ params }: { params: Promise<{ entryId: string }> }) {
  const { entryId } = await params;
  return (
    <Suspense>
      <EntryPage entryId={entryId} />
    </Suspense>
  );
}
