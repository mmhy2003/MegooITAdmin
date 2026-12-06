import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import {
  CONTAINER_VERB_TEXTS,
  CONTAINER_VERBS,
  containerVerbsAllowed,
  sendContainerAction,
} from "@/lib/containers/actions";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("CONTAINER_VERBS and CONTAINER_VERB_TEXTS", () => {
  it("list the three verbs; only Stop needs a reason and is destructive", () => {
    expect(CONTAINER_VERBS).toEqual(["start", "stop", "restart"]);
    expect(CONTAINER_VERBS.map((v) => CONTAINER_VERB_TEXTS[v].button)).toEqual(["Start", "Stop", "Restart"]);
    expect(CONTAINER_VERBS.filter((v) => CONTAINER_VERB_TEXTS[v].needsReason)).toEqual(["stop"]);
    expect(CONTAINER_VERBS.filter((v) => CONTAINER_VERB_TEXTS[v].destructive)).toEqual(["stop"]);
    expect(CONTAINER_VERB_TEXTS.start.what).toBe("Starts the container.");
    expect(CONTAINER_VERB_TEXTS.stop.what).toBe("Stops the container and every process in it.");
    expect(CONTAINER_VERB_TEXTS.restart.what).toBe("Stops the container and starts it again.");
  });
});

describe("containerVerbsAllowed", () => {
  it("disables Start on a running container", () => {
    expect(containerVerbsAllowed("running")).toEqual({ start: false, stop: true, restart: true });
  });

  it("disables Stop on an exited, created or dead container", () => {
    for (const state of ["exited", "created", "dead"]) {
      expect(containerVerbsAllowed(state)).toEqual({ start: true, stop: false, restart: true });
    }
  });

  it("allows every verb on a restarting container", () => {
    expect(containerVerbsAllowed("restarting")).toEqual({ start: true, stop: true, restart: true });
  });
});

describe("sendContainerAction", () => {
  it("posts the verb and the reason to the container's address", async () => {
    const done = { name: "shop-web-1", verb: "stop", at: "2026-12-05T14:02:41Z" };
    vi.mocked(apiFetch).mockResolvedValue(done);
    await expect(sendContainerAction("s1", "abc123", { verb: "stop", reason: "stuck" })).resolves.toEqual(done);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/containers/abc123/actions", {
      body: { verb: "stop", reason: "stuck" },
    });
  });
});
