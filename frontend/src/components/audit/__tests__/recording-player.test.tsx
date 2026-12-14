import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecordingPlayer } from "@/components/audit/recording-player";
import { ApiError } from "@/lib/api";
import { fetchRecording } from "@/lib/remote-sessions";
import { StubViewTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import type { ViewTerminalFactory } from "@/lib/terminal/xterm";

vi.mock("@/lib/remote-sessions", async (orig) => ({
  ...(await orig<typeof import("@/lib/remote-sessions")>()),
  fetchRecording: vi.fn(),
}));

const MAGIC = [0x4d, 0x52, 0x43, 0x31];

/** One event as the backend writes it: kind u8, t u32 BE, len u32 BE, data. */
function event(kind: string, t: number, data: number[] | string = []): number[] {
  const body = typeof data === "string" ? Array.from(data, (c) => c.charCodeAt(0)) : data;
  const head = new Uint8Array(9);
  const view = new DataView(head.buffer);
  view.setUint8(0, kind.charCodeAt(0));
  view.setUint32(1, t);
  view.setUint32(5, body.length);
  return [...head, ...body];
}

function bytes(...events: number[][]): Uint8Array {
  return new Uint8Array([...MAGIC, ...events.flat()]);
}

/** A prompt, `ls` typed at 1.5 s, its answer, then `exit` typed at 65 s; it lasts 1:10. */
const COMPLETE = bytes(
  event("r", 0, [0, 100, 0, 30]),
  event("o", 100, "$ "),
  event("i", 1500, "ls\r"),
  event("o", 1600, "a b\r\n$ "),
  event("i", 65_000, "exit\r"),
  event("o", 65_100, "logout\r\n"),
  event("e", 70_000),
);

/** The same session, cut after the answer at 1.6 s. */
const DAMAGED = bytes(event("r", 0, [0, 100, 0, 30]), event("o", 100, "$ "), event("o", 1600, "a b\r\n"));

let terminals: StubViewTerminal[];
let disposed: StubViewTerminal[];

const factory: ViewTerminalFactory = async () => {
  const terminal = new StubViewTerminal();
  terminals.push(terminal);
  return { terminal, dispose: () => void disposed.push(terminal) };
};

async function loaded(recording: Uint8Array = COMPLETE) {
  vi.mocked(fetchRecording).mockResolvedValue(recording);
  const view = render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} />);
  await screen.findByRole("button", { name: "Play" });
  await vi.waitFor(() => expect(terminals).toHaveLength(1));
  return view;
}

beforeEach(() => {
  terminals = [];
  disposed = [];
  vi.mocked(fetchRecording).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("RecordingPlayer", () => {
  it("shows the loading progress while the recording is read", async () => {
    let progress: ((loaded: number) => void) | undefined;
    vi.mocked(fetchRecording).mockImplementation((_id, onProgress) => {
      progress = onProgress;
      return new Promise(() => {});
    });
    render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} />);

    expect(fetchRecording).toHaveBeenCalledWith("s-ended", expect.any(Function));
    expect(screen.getByRole("status")).toHaveTextContent("Loading the recording…");
    act(() => progress?.(3 * 1024));
    expect(screen.getByRole("status")).toHaveTextContent("Loading the recording… 3.0 KiB");
    expect(screen.queryByRole("button", { name: "Play" })).not.toBeInTheDocument();
  });

  it("shows the controls once loaded, with the time and the duration", async () => {
    await loaded();

    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
    const speed = screen.getByRole("radiogroup", { name: "Speed" });
    expect(within(speed).getAllByRole("radio")).toHaveLength(3);
    expect(within(speed).getByRole("radio", { name: "1×" })).toBeChecked();
    expect(within(speed).getByRole("radio", { name: "2×" })).not.toBeChecked();
    expect(within(speed).getByRole("radio", { name: "4×" })).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Skip idle time" })).not.toBeChecked();
    const position = screen.getByRole("slider", { name: "Position" });
    expect(position).toHaveAttribute("type", "range");
    expect(position).toHaveAttribute("max", "70000");
    expect(position).toHaveValue("0");
    expect(screen.getByText("0:00 / 1:10")).toBeInTheDocument();
    expect(terminals[0].resizes).toEqual([[100, 30]]);
  });

  it("puts the terminal in a pane that scrolls when the recorded size is wider", async () => {
    await loaded();

    const el = screen.getByTestId("terminal");
    expect(el).toContainElement(terminals[0].opened[0]);
    expect(el.parentElement).toHaveClass("overflow-auto");
  });

  it("plays the output into the terminal, and pauses", async () => {
    await loaded();
    vi.useFakeTimers();

    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    act(() => vi.advanceTimersByTime(2000));

    expect(terminals[0].text()).toBe("$ a b\r\n$ ");
    expect(screen.getByText("0:02 / 1:10")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    act(() => vi.advanceTimersByTime(70_000));
    expect(terminals[0].text()).toBe("$ a b\r\n$ ");
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
  });

  it("plays faster at 4×", async () => {
    await loaded();
    vi.useFakeTimers();

    fireEvent.click(screen.getByRole("radio", { name: "4×" }));
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    act(() => vi.advanceTimersByTime(500));

    expect(screen.getByRole("radio", { name: "4×" })).toBeChecked();
    expect(terminals[0].text()).toBe("$ a b\r\n$ ");
  });

  it("skips idle time when switched on", async () => {
    await loaded();

    fireEvent.click(screen.getByRole("switch", { name: "Skip idle time" }));

    expect(screen.getByRole("switch", { name: "Skip idle time" })).toBeChecked();
    // The 63 s gap before `exit` and the 5 s one before the end play as 2 s each.
    expect(screen.getByText("0:00 / 0:05")).toBeInTheDocument();
  });

  it("seeks to the position chosen on the slider", async () => {
    await loaded();

    fireEvent.change(screen.getByRole("slider", { name: "Position" }), { target: { value: "66000" } });

    expect(terminals[0].text()).toBe("$ a b\r\n$ logout\r\n");
    expect(screen.getByText("1:06 / 1:10")).toBeInTheDocument();
  });

  it("starts at the moment it is given, once loaded", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(COMPLETE);
    render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} startAt={66_000} />);

    expect(await screen.findByText("1:06 / 1:10")).toBeInTheDocument();
    expect(terminals[0].text()).toBe("$ a b\r\n$ logout\r\n");
    expect(screen.getByRole("slider", { name: "Position" })).toHaveValue("66000");
  });

  it("starts at the end when the moment is past it", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(COMPLETE);
    render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} startAt={90_000} />);

    expect(await screen.findByText("1:10 / 1:10")).toBeInTheDocument();
  });

  it("hides the typed input until it is switched on, then lists it with its times", async () => {
    await loaded();

    const typed = screen.getByRole("switch", { name: "Typed input" });
    expect(typed).not.toBeChecked();
    expect(screen.queryByRole("list", { name: "Typed input" })).not.toBeInTheDocument();
    expect(screen.queryByText("ls⏎")).not.toBeInTheDocument();

    fireEvent.click(typed);

    const list = screen.getByRole("list", { name: "Typed input" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["0:01ls⏎", "1:05exit⏎"]);
  });

  it("says where a damaged recording ends", async () => {
    await loaded(DAMAGED);

    expect(screen.getByText("The recording is damaged after 0:01.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
  });

  it("says when the recording cannot be decrypted", async () => {
    vi.mocked(fetchRecording).mockRejectedValue(new ApiError(409, "undecryptable"));
    render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} />);

    expect(
      await screen.findByText("This recording cannot be read: its key does not open in the vault."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/AUTH_SECRET_KEY/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Play" })).not.toBeInTheDocument();
    expect(terminals).toEqual([]);
  });

  it("says when the vault is not answering", async () => {
    vi.mocked(fetchRecording).mockRejectedValue(new ApiError(503, "vault_unavailable"));
    render(<RecordingPlayer sessionId="s-ended" createTerminal={factory} />);

    const text = "This recording cannot be opened right now: the vault is not answering. Try again in a moment.";
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Play" })).not.toBeInTheDocument();
    expect(terminals).toEqual([]);
  });

  it("offers no download", async () => {
    const { container } = await loaded();

    expect(container.querySelector("a")).toBeNull();
    expect(screen.queryByText(/download/i)).not.toBeInTheDocument();
  });

  it("stops and disposes of the terminal on unmount", async () => {
    const { unmount } = await loaded();

    unmount();

    expect(disposed).toEqual(terminals);
  });
});
