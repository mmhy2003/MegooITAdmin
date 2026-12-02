import { beforeEach, describe, expect, it, vi } from "vitest";
import { RECORDING_MARKER } from "@/lib/desktop/protocol";
import { createPlayer, fetchDesktopRecording, type RecordingModule } from "@/lib/desktop/replay";
import { ApiError } from "@/lib/api";
import { fetchRecording } from "@/lib/remote-sessions";
import { StubSessionRecording } from "./stub-recording";

vi.mock("@/lib/remote-sessions", async (orig) => ({
  ...(await orig<typeof import("@/lib/remote-sessions")>()),
  fetchRecording: vi.fn(),
}));

const DUMP = "4.size,1.0,4.1024,3.768;4.sync,1.0;";

function bytes(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function text(blob: Blob): Promise<string> {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.readAsText(blob);
  });
}

const MODULE = { SessionRecording: StubSessionRecording } as unknown as RecordingModule;

beforeEach(() => {
  vi.mocked(fetchRecording).mockReset();
  StubSessionRecording.instances = [];
});

describe("fetchDesktopRecording", () => {
  it("strips the end marker of a whole recording and says it is complete", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + RECORDING_MARKER));
    const progress = vi.fn();

    const recording = await fetchDesktopRecording("s-1", progress);

    expect(fetchRecording).toHaveBeenCalledWith("s-1", progress);
    expect(recording.complete).toBe(true);
    expect(await text(recording.blob)).toBe(DUMP);
  });

  it("keeps every byte of a recording without the marker and says it is damaged", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + "4.rect,1.0"));

    const recording = await fetchDesktopRecording("s-1");

    expect(recording.complete).toBe(false);
    expect(await text(recording.blob)).toBe(DUMP + "4.rect,1.0");
  });

  it("says an empty recording is damaged", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(new Uint8Array());

    expect((await fetchDesktopRecording("s-1")).complete).toBe(false);
  });

  it("passes on a refusal of the replay route", async () => {
    vi.mocked(fetchRecording).mockRejectedValue(new ApiError(410, "recording_deleted"));

    await expect(fetchDesktopRecording("s-1")).rejects.toMatchObject({ detail: "recording_deleted" });
  });
});

describe("createPlayer", () => {
  it("plays, pauses and seeks the SessionRecording of the Blob", () => {
    const blob = new Blob([DUMP]);
    const player = createPlayer(blob, MODULE);
    const recording = StubSessionRecording.instances[0];
    expect(recording.source).toBe(blob);
    expect(player.display).toBe(recording.display);

    player.play();
    expect(player.playing()).toBe(true);
    player.pause();
    expect(player.playing()).toBe(false);
    player.seek(1500);
    expect(player.position()).toBe(1500);
  });

  it("passes on the recording's load, progress, error and its changes", () => {
    const player = createPlayer(new Blob([DUMP]), MODULE);
    const recording = StubSessionRecording.instances[0];
    const seen: string[] = [];
    player.onprogress = (duration) => seen.push(`progress ${duration}`);
    player.onload = () => seen.push("load");
    player.onerror = () => seen.push("error");
    player.onchange = () => seen.push("change");

    recording.progress(4000);
    expect(player.duration()).toBe(4000);
    recording.load();
    player.play();
    player.pause();
    player.seek(10);
    recording.fail();

    expect(seen).toEqual(["progress 4000", "load", "change", "change", "change", "error"]);
  });

  it("stops loading and playing when disposed", () => {
    const player = createPlayer(new Blob([DUMP]), MODULE);
    const recording = StubSessionRecording.instances[0];
    player.play();

    player.dispose();

    expect(recording.playing).toBe(false);
    expect(recording.aborted).toBe(true);
  });
});
