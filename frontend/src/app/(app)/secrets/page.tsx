import type { Metadata } from "next";
import { Suspense } from "react";
import { SecretsPage } from "@/components/secrets/secrets-page";
import { navItem } from "@/lib/navigation";

export const metadata: Metadata = { title: navItem("/secrets").title };

export default function SecretsRoute() {
  return (
    <Suspense>
      <SecretsPage />
    </Suspense>
  );
}
