import type { Metadata } from "next";
import { Suspense } from "react";
import { SessionPage } from "@/components/audit/session-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/audit").title };

export default async function SessionRoute({ params }: { params: Promise<{ sessionId: string }> }) {
  const { sessionId } = await params;
  return (
    <Suspense>
      <SessionPage sessionId={sessionId} />
    </Suspense>
  );
}
