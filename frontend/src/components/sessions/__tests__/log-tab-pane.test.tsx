import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { LogTabPane } from "@/components/sessions/log-tab-pane";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { apiFetch } from "@/lib/api";
import { DEFAULT_SETTINGS, queryOf, type LogSource, type ViewState } from "@/lib/logs/sources";
import type { LogTabSnapshot } from "@/lib/logs/tab";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const A = "6f1c2a8e-4b3d-4e5f-9a0b-1c2d3e4f5a6b";
const WEB_01 = server("web-01", null, { id: A, can_view_logs: true });
const JOURNAL: LogSource = { kind: "journal", server_id: A, unit: "nginx.service", priority: null, this_boot: false };
const VIEW: ViewState = { sources: [JOURNAL], settings: DEFAULT_SETTINGS };

let store: TerminalStore;

/** Opens one log tab and draws its pane from the workspace's snapshot. */
function Workspace() {
  const current = useTerminalStore();
  const { sessions } = useTerminals();
  useEffect(() => {
    store = current;
    if (current.snapshot().sessions.length === 0) current.openLogs(VIEW);
  }, [current]);
  const tab = sessions.find((s): s is LogTabSnapshot => s.kind === "logs");
  return tab ? <LogTabPane snapshot={tab} servers={[WEB_01]} /> : null;
}

async function renderPane() {
  render(
    <TerminalProvider>
      <Workspace />
    </TerminalProvider>,
  );
  await act(async () => {});
}

function logSnapshot(): LogTabSnapshot {
  return store.snapshot().sessions[0] as LogTabSnapshot;
}

let restore: () => void;
beforeEach(() => {
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  installFakeWebSocket();
  restore = mockElementSize();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  restore();
  vi.unstubAllGlobals();
});

describe("LogTabPane", () => {
  it("edits go to the store", async () => {
    await renderPane();
    await userEvent.click(screen.getByRole("button", { name: "Wrap" }));
    expect(logSnapshot().view.settings.wrap).toBe(true);
    expect(screen.getByRole("button", { name: "Wrap" })).toHaveAttribute("aria-pressed", "true");
  });

  it("Open in Logs carries the view", async () => {
    await renderPane();
    expect(screen.getByRole("link", { name: "Open in Logs" })).toHaveAttribute("href", `/logs?${queryOf(VIEW)}`);
    await userEvent.click(screen.getByRole("button", { name: "Wrap" }));
    expect(screen.getByRole("link", { name: "Open in Logs" })).toHaveAttribute(
      "href",
      `/logs?${queryOf(logSnapshot().view)}`,
    );
  });

  it("draws nothing when its tab is gone", () => {
    const gone: LogTabSnapshot = { kind: "logs", id: "gone", view: VIEW, status: "live" };
    const { container } = render(
      <TerminalProvider>
        <LogTabPane snapshot={gone} servers={[WEB_01]} />
      </TerminalProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
