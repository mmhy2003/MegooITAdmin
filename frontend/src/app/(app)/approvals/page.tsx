import type { Metadata } from "next";
import { Suspense } from "react";
import { ApprovalsPage } from "@/components/approvals/approvals-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/approvals").title };

export default function ApprovalsRoute() {
  return (
    <Suspense>
      <ApprovalsPage />
    </Suspense>
  );
}
