import type { Metadata } from "next";
import { AuditPage } from "@/components/audit/audit-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/audit").title };

export default function Page() {
  return <AuditPage />;
}
