import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DesktopPlayer } from "@/components/audit/desktop-player";
import { ApiError } from "@/lib/api";
import { StubSessionRecording } from "@/lib/desktop/__tests__/stub-recording";
import { RECORDING_MARKER } from "@/lib/desktop/protocol";
import { createPlayer, type PlayerFactory, type RecordingModule } from "@/lib/desktop/replay";
import { fetchRecording } from "@/lib/remote-sessions";

vi.mock("@/lib/auth/navigate");
vi.mock("@/lib/remote-sessions", async (orig) => ({
  ...(await orig<typeof import("@/lib/remote-sessions")>()),
  fetchRecording: vi.fn(),
}));

const DUMP = "4.size,1.0,4.1024,3.768;4.sync,1.0;";
const MODULE = { SessionRecording: StubSessionRecording } as unknown as RecordingModule;
const factory: PlayerFactory = async (blob) => createPlayer(blob, MODULE);

function bytes(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function recording(): StubSessionRecording {
  return StubSessionRecording.instances[StubSessionRecording.instances.length - 1];
}

/** Renders the player of a recording that loads at once, 65 seconds long. */
async function renderLoaded(dump = DUMP + RECORDING_MARKER) {
  vi.mocked(fetchRecording).mockResolvedValue(bytes(dump));
  render(<DesktopPlayer sessionId="s-1" createPlayer={factory} />);
  await screen.findByRole("button", { name: "Play" });
  act(() => {
    recording().progress(65_000);
    recording().load();
  });
}

beforeEach(() => {
  vi.mocked(fetchRecording).mockReset();
  StubSessionRecording.instances = [];
});

describe("DesktopPlayer", () => {
  it("shows the bytes read while the recording downloads", async () => {
    vi.mocked(fetchRecording).mockImplementation((_id, onProgress) => {
      onProgress?.(2048);
      return new Promise(() => {});
    });
    render(<DesktopPlayer sessionId="s-1" createPlayer={factory} />);

    expect(await screen.findByRole("status")).toHaveTextContent("Loading the recording… 2.0 KiB");
    expect(fetchRecording).toHaveBeenCalledWith("s-1", expect.any(Function));
  });

  it("plays the recording without its marker, on its display, and pauses it", async () => {
    await renderLoaded();

    expect(recording().source.size).toBe(DUMP.length);
    expect(screen.getByTestId("desktop-replay")).toContainElement(recording().display.element);
    expect(screen.getByText("0:00 / 1:05")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Speed" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(recording().playing).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(recording().playing).toBe(false);
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
  });

  it("seeks with the position slider", async () => {
    await renderLoaded();

    fireEvent.change(screen.getByRole("slider", { name: "Position" }), { target: { value: "30000" } });

    expect(recording().position).toBe(30_000);
    expect(screen.getByText("0:30 / 1:05")).toBeInTheDocument();
  });

  it("seeks to the moment it is given once loaded, and only once", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + RECORDING_MARKER));
    render(<DesktopPlayer sessionId="s-1" createPlayer={factory} startAt={30_000} />);
    await screen.findByRole("button", { name: "Play" });
    const seek = vi.spyOn(recording(), "seek");

    act(() => recording().progress(65_000));
    expect(seek).not.toHaveBeenCalled();
    act(() => recording().load());
    expect(seek).toHaveBeenCalledTimes(1);
    expect(recording().position).toBe(30_000);
    expect(screen.getByText("0:30 / 1:05")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("slider", { name: "Position" }), { target: { value: "10000" } });
    act(() => recording().load());
    expect(seek).toHaveBeenCalledTimes(2);
    expect(recording().position).toBe(10_000);
  });

  it("seeks no further than the end", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + RECORDING_MARKER));
    render(<DesktopPlayer sessionId="s-1" createPlayer={factory} startAt={90_000} />);
    await screen.findByRole("button", { name: "Play" });

    act(() => {
      recording().progress(65_000);
      recording().load();
    });

    expect(recording().position).toBe(65_000);
  });

  it("scales the screen down to the width of its box", async () => {
    await renderLoaded();
    const box = screen.getByTestId("desktop-replay");
    Object.defineProperty(box, "clientWidth", { configurable: true, value: 512 });

    act(() => recording().display.onresize?.(1024, 768));
    expect(recording().display.scaled).toBe(0.5);

    Object.defineProperty(box, "clientWidth", { configurable: true, value: 2048 });
    act(() => recording().display.onresize?.(1024, 768));
    expect(recording().display.scaled).toBe(1);
  });

  it("says a recording without its end marker is damaged, and plays it", async () => {
    await renderLoaded(DUMP);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "This recording is damaged: it plays up to the last piece that could be read.",
    );
    expect(recording().source.size).toBe(DUMP.length);
    expect(screen.getByRole("button", { name: "Play" })).toBeEnabled();
  });

  it("says why a recording does not play", async () => {
    vi.mocked(fetchRecording).mockRejectedValue(new ApiError(410, "recording_deleted"));
    render(<DesktopPlayer sessionId="s-1" createPlayer={factory} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This recording was deleted after the group's retention.",
    );
  });

  it("says a stream that is not a recording cannot be read", async () => {
    await renderLoaded();

    act(() => recording().fail());

    expect(screen.getByRole("alert")).toHaveTextContent("This recording cannot be read.");
  });

  it("says the player could not be loaded, as after a redeploy", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + RECORDING_MARKER));
    const missing: PlayerFactory = () => Promise.reject(new Error("Loading chunk failed"));
    render(<DesktopPlayer sessionId="s-1" createPlayer={missing} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This page could not load the player. Reload the page and try again.",
    );
  });

  it("stops the recording when it goes away", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(bytes(DUMP + RECORDING_MARKER));
    const { unmount } = render(<DesktopPlayer sessionId="s-1" createPlayer={factory} />);
    fireEvent.click(await screen.findByRole("button", { name: "Play" }));

    unmount();

    expect(recording().playing).toBe(false);
    expect(recording().aborted).toBe(true);
  });
});
