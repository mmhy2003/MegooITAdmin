import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuditPage } from "@/components/audit/audit-page";
import type { PlatformRole } from "@/lib/access";
import { apiFetch } from "@/lib/api";
import type { AgentSessionPage, AuditEvent, AuditOptions, ChainOut, EventPage, StoryPage } from "@/lib/audit/api";
import type { SessionList } from "@/lib/remote-sessions";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const EMPTY: SessionList = { items: [], has_more: false, people: [], servers: [] };
const OPTIONS: AuditOptions = {
  people: [],
  profiles: [],
  models: [],
  systems: [],
  categories: [],
  actions: [],
  servers: [],
  groups: [],
  tags: [],
};
const NO_AGENT_SESSIONS: AgentSessionPage = { items: [], next_before: null };
const NO_STORIES: StoryPage = { items: [], next_before: null };
const CHAIN: ChainOut = {
  root: {
    kind: "alert",
    id: "al-1",
    title: "Disk almost full on web-01",
    status: "fired",
    risk_class: null,
    items: [],
  },
  count: 0,
  first_time: null,
  last_time: null,
  truncated: false,
};

function agentEvent(resultDetail: Record<string, unknown> | null): AuditEvent {
  return {
    seq: 7,
    time: "2026-12-01T09:00:00Z",
    actor: { type: "agent", id: null, name: "Disk helper", details: {} },
    on_behalf_of: { id: "u-me", name: "Me" },
    action: "agent.tool_called",
    category: "agent",
    target: null,
    context: {},
    source: { ip: null, user_agent: null, auth_method: null, mfa: null },
    reason: null,
    change: null,
    result: "success",
    result_detail: resultDetail,
    risk_class: null,
    hash: "aa",
    prev_hash: "bb",
  };
}

let events: EventPage;
let push: ReturnType<typeof vi.fn>;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function mockMe(platform_role: PlatformRole | null) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") {
      return {
        user: { id: "u-me", name: "Me", email: "me@example.com", platform_role },
        password_changed_at: "2026-11-01T00:00:00Z",
        totp_confirmed_at: null,
        recovery_codes_left: 10,
        grants: [],
      };
    }
    if (path.startsWith("/remote-sessions")) return EMPTY;
    if (path.startsWith("/audit/events")) return events;
    if (path === "/audit/options") return OPTIONS;
    if (path === "/audit/views") return [];
    if (path.startsWith("/audit/agent-sessions")) return NO_AGENT_SESSIONS;
    if (path.startsWith("/audit/chain")) return CHAIN;
    if (path.startsWith("/audit/approvals")) return NO_STORIES;
    throw new Error(`unexpected ${path}`);
  });
}

function eventPaths(): string[] {
  return vi
    .mocked(apiFetch)
    .mock.calls.map(([path]) => path)
    .filter((path) => path.startsWith("/audit/events"));
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  events = { items: [], next_before: null };
  query("");
});

describe("AuditPage", () => {
  it("shows an Operator, who has no platform role, four views and no Sessions", async () => {
    mockMe(null);
    render(<AuditPage />);

    await screen.findByRole("tablist", { name: "Audit" });
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(tabs).toEqual(["Timeline", "Approvals", "Human activity", "AI activity"]);
    expect(screen.getByRole("tab", { name: "Timeline" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByText("Not built yet")).not.toBeInTheDocument();
    await waitFor(() => expect(eventPaths()).toHaveLength(1));
  });

  it.each<PlatformRole>(["owner", "auditor"])("shows the %s five views", async (role) => {
    mockMe(role);
    render(<AuditPage />);

    await screen.findByRole("tablist", { name: "Audit" });
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(tabs).toEqual(["Timeline", "Approvals", "Human activity", "AI activity", "Sessions"]);
  });

  it("falls back to the Timeline when someone without a platform role asks for Sessions", async () => {
    query("view=sessions");
    mockMe(null);
    render(<AuditPage />);

    expect(await screen.findByRole("tab", { name: "Timeline" })).toHaveAttribute("aria-selected", "true");
    expect(apiFetch).not.toHaveBeenCalledWith("/remote-sessions", expect.anything());
  });

  it("keeps nothing but the view when a tab is chosen", async () => {
    query("view=timeline&person=u-x&q=disk");
    mockMe("auditor");
    const user = userEvent.setup();
    render(<AuditPage />);

    await user.click(await screen.findByRole("tab", { name: "AI activity" }));

    expect(push).toHaveBeenCalledWith("/audit?view=ai");
  });

  it("fixes the actor type to agent in the AI activity view and shows its cost", async () => {
    query("view=ai");
    events = {
      items: [
        agentEvent({ input_tokens: 1200, output_tokens: 300, cost_microusd: 4500 }),
        { ...agentEvent(null), seq: 6 },
      ],
      next_before: null,
    };
    mockMe(null);
    render(<AuditPage />);

    expect(await screen.findByText("1200/300 · $0.0045")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Cost" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "AI activity" })).toHaveAttribute("aria-selected", "true");
    const [path] = eventPaths();
    expect(new URLSearchParams(path.split("?")[1]).get("actor_type")).toBe("agent");
  });

  it("fixes the actor type to human in the Human activity view", async () => {
    query("view=human");
    mockMe(null);
    render(<AuditPage />);

    await waitFor(() => expect(eventPaths()).toHaveLength(1));
    const [path] = eventPaths();
    expect(new URLSearchParams(path.split("?")[1]).get("actor_type")).toBe("human");
  });

  it("shows the proposals in the Approvals view", async () => {
    query("view=approvals&outcome=waiting");
    mockMe(null);
    render(<AuditPage />);

    expect(await screen.findByText("No proposals match these filters")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Approvals" })).toHaveAttribute("aria-selected", "true");
    const [path] = vi
      .mocked(apiFetch)
      .mock.calls.map(([p]) => p)
      .filter((p) => p.startsWith("/audit/approvals"));
    expect(new URLSearchParams(path.split("?")[1]).get("outcome")).toBe("waiting");
    expect(eventPaths()).toHaveLength(0);
  });

  it("shows an Auditor the remote sessions in the Sessions view", async () => {
    query("view=sessions");
    mockMe("auditor");
    render(<AuditPage />);

    expect(await screen.findByText("No sessions yet.")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Sessions" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "Remote sessions" })).toHaveAttribute("aria-pressed", "true");
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions", { background: false });
    expect(apiFetch).not.toHaveBeenCalledWith("/audit/agent-sessions");
  });

  it("switches the Sessions view to agent sessions", async () => {
    query("view=sessions");
    mockMe("owner");
    const user = userEvent.setup();
    const { rerender } = render(<AuditPage />);

    await user.click(await screen.findByRole("button", { name: "Agent sessions" }));
    expect(push).toHaveBeenCalledWith("/audit?view=sessions&sessions=agent");

    query("view=sessions&sessions=agent");
    rerender(<AuditPage />);

    expect(await screen.findByText("No agent sessions yet.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Agent sessions" })).toHaveAttribute("aria-pressed", "true");
    expect(apiFetch).toHaveBeenCalledWith("/audit/agent-sessions");
  });

  it("shows the chain of ?chain= full width under the views", async () => {
    query("view=ai&chain=31");
    mockMe("auditor");
    render(<AuditPage />);

    expect(await screen.findByText("Disk almost full on web-01")).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/audit/chain?event=31");
    expect(screen.getByRole("tab", { name: "AI activity" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "Back to the Timeline" })).toBeInTheDocument();
    expect(eventPaths()).toHaveLength(0);
  });
});
