import type { Metadata } from "next";
import { Suspense } from "react";
import { KbPage } from "@/components/kb/kb-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/knowledge-base").title };

export default function KnowledgeBasePage() {
  return (
    <Suspense>
      <KbPage />
    </Suspense>
  );
}
