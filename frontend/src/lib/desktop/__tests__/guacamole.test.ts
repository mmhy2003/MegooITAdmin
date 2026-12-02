import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadGuacamole } from "@/lib/desktop/guacamole";

/** A Guacamole dump as the replay route sends it: two frames a second apart, then the end marker. */
const DUMP =
  "4.size,1.0,4.1024,3.768;" +
  "4.rect,1.0,1.0,1.0,2.10,2.10;" +
  "5.cfill,2.14,1.0,3.255,1.0,1.0,3.255;" +
  "4.sync,1.0;" +
  "4.rect,1.0,2.20,2.20,2.10,2.10;" +
  "4.sync,4.1000;" +
  "9.megoo-end;";

/**
 * jsdom has no canvas, and the player's display draws on one and exports its frames as images. This 2D context keeps
 * what is set on it and does nothing when it is called, which is all a recording needs to load and seek.
 */
function fakeContext(canvas: HTMLCanvasElement): CanvasRenderingContext2D {
  const state: Record<string | symbol, unknown> = { canvas };
  return new Proxy(state, {
    get: (target, key) => (key in target ? target[key] : () => undefined),
    set: (target, key, value) => {
      target[key] = value;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
}

beforeEach(() => {
  const getContext = function (this: HTMLCanvasElement) {
    return fakeContext(this);
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    getContext as unknown as HTMLCanvasElement["getContext"],
  );
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,");
});

describe("loadGuacamole", () => {
  it("loads the library once, with the pieces a desktop and a replay use", async () => {
    const first = await loadGuacamole();
    const second = await loadGuacamole();
    expect(second).toBe(first);
    for (const name of ["Client", "SessionRecording", "Keyboard", "Mouse", "Parser"] as const) {
      expect(typeof first[name]).toBe("function");
    }
  });

  it("plays a recording from a Blob: its duration, and a seek that completes", async () => {
    const Guacamole = await loadGuacamole();
    const recording = new Guacamole.SessionRecording(new Blob([DUMP]));
    await new Promise<void>((resolve) => {
      recording.onload = () => resolve();
    });
    expect(recording.getDuration()).toBe(1000);
    await new Promise<void>((resolve) => recording.seek(500, resolve));
    recording.disconnect();
  });
});
