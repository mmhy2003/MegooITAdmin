"use client";

import { useEffect, useState } from "react";
import { SessionsList } from "@/components/audit/sessions-list";
import { PlaceholderPage } from "@/components/placeholder-page";
import type { Me } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import type { PlatformRole } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { cn } from "@/lib/utils";

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

/** The Audit page: Sessions for an Owner or an Auditor; the timeline comes in Phase 4, and anyone else waits for it. */
export function AuditPage() {
  // `undefined` while /auth/me is read; `null` for a person with no platform role.
  const [role, setRole] = useState<PlatformRole | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<Me>("/auth/me").then(
      (me) => setRole(me.user.platform_role),
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }, []);

  if (error) return <Alert variant="destructive">{messageFor(error)}</Alert>;
  if (role === undefined) return <Skeleton className="h-40 w-full" />;
  if (role === null) return <PlaceholderPage href="/audit" />;
  return (
    <div className="space-y-6">
      <div role="tablist" aria-label="Audit" className="flex gap-1 border-b">
        <button
          type="button"
          role="tab"
          aria-selected={false}
          aria-disabled
          className={cn(TAB, "cursor-not-allowed border-transparent text-muted-foreground")}
        >
          Timeline <span className="text-xs">Phase 4</span>
        </button>
        <button type="button" role="tab" aria-selected className={cn(TAB, "border-ring text-foreground")}>
          Sessions
        </button>
      </div>
      <SessionsList role={role} />
    </div>
  );
}
