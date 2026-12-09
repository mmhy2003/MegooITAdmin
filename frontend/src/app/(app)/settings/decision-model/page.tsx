import type { Metadata } from "next";
import { DecisionModelPage } from "@/components/settings/decision-model-page";

export const metadata: Metadata = { title: "Decision model" };

export default function DecisionModelRoute() {
  return <DecisionModelPage />;
}
