import { ApprovalsProvider } from "@/components/approvals/approvals-provider";
import { AppSidebar } from "@/components/shell/app-sidebar";
import type { AccountUser } from "@/components/shell/account-menu";
import { SiteHeader } from "@/components/shell/site-header";
import { TerminalProvider } from "@/components/terminal/terminal-provider";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";

export function AppShell({
  defaultOpen,
  user,
  children,
}: {
  defaultOpen: boolean;
  user: AccountUser;
  children: React.ReactNode;
}) {
  return (
    <>
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-surface focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <TerminalProvider>
        <ApprovalsProvider>
          <SidebarProvider defaultOpen={defaultOpen}>
            <AppSidebar />
            <SidebarInset>
              <SiteHeader user={user} />
              <main id="main" tabIndex={-1} className="flex-1 p-6 outline-none">
                {children}
              </main>
            </SidebarInset>
          </SidebarProvider>
        </ApprovalsProvider>
      </TerminalProvider>
    </>
  );
}
