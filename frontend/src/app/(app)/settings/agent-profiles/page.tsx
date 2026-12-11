import type { Metadata } from "next";
import { AgentProfilesPage } from "@/components/settings/agent-profiles-page";

export const metadata: Metadata = { title: "Agent profiles" };

export default function AgentProfilesRoute() {
  return <AgentProfilesPage />;
}
