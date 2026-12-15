import type { Metadata } from "next";
import { Suspense } from "react";
import { AuditPage } from "@/components/audit/audit-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/audit").title };

export default function Page() {
  return (
    <Suspense>
      <AuditPage />
    </Suspense>
  );
}
