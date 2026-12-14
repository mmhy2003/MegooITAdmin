"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { usePendingApprovals } from "@/components/approvals/approvals-provider";
import { Wordmark } from "@/components/shell/wordmark";
import { useOpenTerminalCount } from "@/components/terminal/terminal-provider";
import {
  Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader,
  SidebarMenu, SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, useSidebar,
} from "@/components/ui/sidebar";
import { isActive, NAV_GROUPS } from "@/lib/navigation";
import { cn } from "@/lib/utils";

// the current page: cyan text and a glowing bar on its left edge
const ACTIVE =
  "relative data-[active=true]:font-semibold data-[active=true]:text-cyan-ink data-[active=true]:before:absolute data-[active=true]:before:inset-y-1 data-[active=true]:before:left-0 data-[active=true]:before:w-0.5 data-[active=true]:before:rounded-full data-[active=true]:before:bg-cyan data-[active=true]:before:shadow-(--glow-cyan)";

export function AppSidebar() {
  const pathname = usePathname();
  const { isMobile, setOpenMobile } = useSidebar();
  // the connected terminals and desktops
  const openSessions = useOpenTerminalCount();
  // the proposals the person can approve now
  const pending = usePendingApprovals();

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <Wordmark />
      </SidebarHeader>
      <SidebarContent>
        <nav aria-label="Main" className="flex flex-col">
          {NAV_GROUPS.map((group, index) => (
            <SidebarGroup
              key={group.label}
              className={cn(index > 0 && "group-data-[collapsible=icon]:border-t group-data-[collapsible=icon]:border-sidebar-border")}
            >
              <SidebarGroupLabel className="text-[11px] uppercase tracking-wider">{group.label}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {group.items.map((item) => {
                    const active = isActive(pathname, item.href);
                    return (
                      <SidebarMenuItem key={item.href}>
                        <SidebarMenuButton asChild isActive={active} tooltip={item.title} className={ACTIVE}>
                          <Link
                            href={item.href}
                            aria-current={active ? "page" : undefined}
                            onClick={() => {
                              if (isMobile) setOpenMobile(false);
                            }}
                          >
                            <item.icon aria-hidden />
                            <span>{item.title}</span>
                            {item.href === "/approvals" && pending > 0 && (
                              // the number hides when the sidebar collapses to icons; this dot stands in for it
                              <span
                                data-testid="approvals-dot"
                                aria-hidden
                                className="absolute left-5 top-1.5 hidden size-2 rounded-full bg-amber group-data-[collapsible=icon]:block"
                              />
                            )}
                          </Link>
                        </SidebarMenuButton>
                        {item.href === "/sessions" && openSessions > 0 && (
                          <SidebarMenuBadge
                            role="status"
                            aria-label={`${openSessions} open session${openSessions === 1 ? "" : "s"}`}
                          >
                            {openSessions}
                          </SidebarMenuBadge>
                        )}
                        {item.href === "/approvals" && pending > 0 && (
                          <SidebarMenuBadge
                            role="status"
                            aria-label={`${pending} proposal${pending === 1 ? "" : "s"} waiting for you`}
                            className="bg-amber/20 text-amber-ink"
                          >
                            {pending}
                          </SidebarMenuBadge>
                        )}
                      </SidebarMenuItem>
                    );
                  })}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))}
        </nav>
      </SidebarContent>
    </Sidebar>
  );
}
