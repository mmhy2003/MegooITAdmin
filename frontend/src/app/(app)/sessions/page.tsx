import type { Metadata } from "next";
import { SessionsPage } from "@/components/terminal/sessions-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/sessions").title };

export default function SessionsRoute() {
  return <SessionsPage />;
}
