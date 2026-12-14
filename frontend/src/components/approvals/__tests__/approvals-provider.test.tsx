import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { ApprovalsProvider, useInboxStamp, usePendingApprovals } from "@/components/approvals/approvals-provider";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

function Probe() {
  const count = usePendingApprovals();
  const stamp = useInboxStamp();
  return <p>{`count=${count} stamp=${stamp === null ? "none" : stamp}`}</p>;
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

beforeEach(() => {
  vi.useFakeTimers();
  installFakeWebSocket();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("ApprovalsProvider", () => {
  it("gives 0 and no stamp before a message, then the socket's count and stamp", () => {
    render(
      <ApprovalsProvider>
        <Probe />
      </ApprovalsProvider>,
    );
    expect(screen.getByText("count=0 stamp=none")).toBeInTheDocument();
    expect(FakeWebSocket.instances).toHaveLength(1);
    act(() => {
      latest().open();
      latest().receive({ type: "inbox", count: 2, stamp: "a" });
    });
    expect(screen.getByText("count=2 stamp=a")).toBeInTheDocument();
  });

  it("closes its socket when it unmounts", () => {
    const { unmount } = render(
      <ApprovalsProvider>
        <Probe />
      </ApprovalsProvider>,
    );
    const socket = latest();
    act(() => socket.open());
    unmount();
    expect(socket.closedByClient).toBe(true);
  });

  it("gives 0 and no stamp outside the provider, with no socket", () => {
    render(<Probe />);
    expect(screen.getByText("count=0 stamp=none")).toBeInTheDocument();
    expect(FakeWebSocket.instances).toHaveLength(0);
  });
});
