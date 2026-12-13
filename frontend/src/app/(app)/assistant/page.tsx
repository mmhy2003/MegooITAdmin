import type { Metadata } from "next";
import { Suspense } from "react";
import { AssistantPage } from "@/components/assistant/assistant-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/assistant").title };

export default function AssistantRoute() {
  return (
    <Suspense>
      <AssistantPage />
    </Suspense>
  );
}
