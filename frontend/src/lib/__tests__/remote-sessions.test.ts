import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import {
  auditSessionHref,
  endReasonLabel,
  fetchRecording,
  getSession,
  listFileActions,
  listSessions,
  PROTOCOL_LABELS,
  RECORDING_STATE_TEXTS,
  terminateSession,
} from "@/lib/remote-sessions";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

function answer(body: unknown, status = 200) {
  fetchMock.mockResolvedValue(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

function call(index = 0): [string, RequestInit] {
  return fetchMock.mock.calls[index] as [string, RequestInit];
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("listSessions", () => {
  const empty = { items: [], has_more: false, people: [], servers: [] };

  it("puts every filter and the page in the query", async () => {
    answer(empty);

    await expect(
      listSessions({ state: "live", person: "u-1", server: "web 01", since: "2026-11-01T00:00:00Z" }, 2),
    ).resolves.toEqual(empty);

    expect(call()[0]).toBe(
      "/api/remote-sessions?state=live&person=u-1&server=web+01&since=2026-11-01T00%3A00%3A00Z&page=2",
    );
    expect(call()[1].method).toBe("GET");
  });

  it("leaves out empty filters and the first page", async () => {
    answer(empty);
    await listSessions({ state: undefined, person: "", server: "", since: undefined });
    expect(call()[0]).toBe("/api/remote-sessions");

    answer(empty);
    await listSessions({ state: "ended" }, 1);
    expect(call(1)[0]).toBe("/api/remote-sessions?state=ended");
  });

  it("puts the type in the query", async () => {
    answer(empty);
    await listSessions({ type: "desktop", state: "live" });
    expect(call()[0]).toBe("/api/remote-sessions?state=live&type=desktop");
  });

  it("marks a background re-read", async () => {
    answer(empty);
    await listSessions({}, 1, true);
    expect(call()[1].headers).toEqual({ "x-megoo-background": "1" });
  });
});

describe("PROTOCOL_LABELS", () => {
  it("names the three protocols", () => {
    expect(PROTOCOL_LABELS).toEqual({ ssh: "SSH", rdp: "RDP", vnc: "VNC" });
  });
});

describe("getSession", () => {
  it("reads one session", async () => {
    answer({ id: "s-1" });
    await expect(getSession("s-1")).resolves.toEqual({ id: "s-1" });
    expect(call()[0]).toBe("/api/remote-sessions/s-1");
  });
});

describe("listFileActions", () => {
  it("reads the session's file actions", async () => {
    answer({ items: [], truncated: false });
    await expect(listFileActions("s-1")).resolves.toEqual({ items: [], truncated: false });
    expect(call()[0]).toBe("/api/remote-sessions/s-1/file-actions");
    expect(call()[1].headers).toBeUndefined();
  });

  it("marks a background re-read", async () => {
    answer({ items: [], truncated: false });
    await listFileActions("s-1", true);
    expect(call()[1].headers).toEqual({ "x-megoo-background": "1" });
  });
});

describe("terminateSession", () => {
  it("posts the reason", async () => {
    answer({ closed: true });

    await expect(terminateSession("s-1", "Left a root shell open")).resolves.toEqual({ closed: true });

    const [url, init] = call();
    expect(url).toBe("/api/remote-sessions/s-1/terminate");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ reason: "Left a root shell open" }));
  });

  it("posts a null reason", async () => {
    answer({ closed: false });
    await terminateSession("s-1", null);
    expect(call()[1].body).toBe(JSON.stringify({ reason: null }));
  });
});

describe("fetchRecording", () => {
  function streamOf(...pieces: number[][]): ReadableStream<Uint8Array> {
    return new ReadableStream({
      start(controller) {
        for (const piece of pieces) controller.enqueue(new Uint8Array(piece));
        controller.close();
      },
    });
  }

  it("reads the stream, reports the bytes loaded, and returns them joined", async () => {
    fetchMock.mockResolvedValue(new Response(streamOf([1, 2, 3], [4, 5]), { status: 200 }));
    const progress: number[] = [];

    const bytes = await fetchRecording("s-1", (loaded) => progress.push(loaded));

    expect(Array.from(bytes)).toEqual([1, 2, 3, 4, 5]);
    expect(progress).toEqual([3, 5]);
    const [url, init] = call();
    expect(url).toBe("/api/remote-sessions/s-1/recording");
    expect(init.credentials).toBe("same-origin");
  });

  it("throws the refusal's detail", async () => {
    answer({ detail: "recording_deleted" }, 410);

    const error = await fetchRecording("s-1").then(() => null, (e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 410, detail: "recording_deleted" });
  });

  it("throws invalid on a refusal without a JSON detail", async () => {
    fetchMock.mockResolvedValue(new Response("oops", { status: 500 }));
    await expect(fetchRecording("s-1")).rejects.toMatchObject({ status: 500, detail: "invalid" });
  });

  it("throws unreachable when the stream breaks off", async () => {
    const broken = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array([1]));
        controller.error(new TypeError("network error"));
      },
    });
    fetchMock.mockResolvedValue(new Response(broken, { status: 200 }));

    await expect(fetchRecording("s-1")).rejects.toMatchObject({ status: 0, detail: "unreachable" });
  });

  it("throws unreachable when the server does not answer", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(fetchRecording("s-1")).rejects.toMatchObject({ status: 0, detail: "unreachable" });
  });
});

describe("endReasonLabel", () => {
  it.each([
    ["exited", "Exited"],
    ["idle", "Idle timeout"],
    ["terminated", "Ended by an Owner"],
    ["recording_failed", "Recording failed"],
    ["recording_limit", "Recording limit"],
    ["backend_restarted", "Backend restarted"],
    ["disconnected", "Browser left"],
    ["signed_out", "Signed out"],
    ["forbidden", "Access removed"],
    ["not_found", "Access removed"],
    ["account_not_allowed", "Access removed"],
    ["connection_lost", "Connection lost"],
    ["error", "Error"],
    ["something_new", "Ended"],
    ["toString", "Ended"],
  ])("%s → %s", (reason, label) => {
    expect(endReasonLabel(reason)).toBe(label);
  });

  it("gives nothing for a session that has not ended", () => {
    expect(endReasonLabel(null)).toBe("");
  });
});

describe("RECORDING_STATE_TEXTS", () => {
  it("names each state", () => {
    expect(RECORDING_STATE_TEXTS).toEqual({
      live: "Live",
      available: "Available",
      deleted: "Deleted after retention",
      not_recorded: "Not recorded",
    });
  });
});

describe("auditSessionHref", () => {
  it("is the session's audit page", () => {
    expect(auditSessionHref("0b6c-42")).toBe("/audit/sessions/0b6c-42");
  });
});
