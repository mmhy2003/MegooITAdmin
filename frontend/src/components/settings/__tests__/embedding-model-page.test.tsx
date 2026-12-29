import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EmbeddingModelPage } from "@/components/settings/embedding-model-page";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import type { EmbeddingModelSettings, EmbeddingTestResult } from "@/lib/embedding-model";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const NOT_SET_UP: EmbeddingModelSettings = {
  enabled: false,
  model: null,
  api_base: null,
  key_set: false,
  key_changed_at: null,
  updated_at: "2026-12-01T10:00:00Z",
  ready: 0,
  total: 5,
  last_failure: null,
  last_failure_at: null,
  retry_at: null,
};
const ON: EmbeddingModelSettings = {
  ...NOT_SET_UP,
  enabled: true,
  model: "openai/text-embedding-3-small",
  key_set: true,
  key_changed_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
  ready: 5,
};
const PREPARING: EmbeddingModelSettings = { ...ON, ready: 2 };
const FAILING: EmbeddingModelSettings = {
  ...PREPARING,
  last_failure: "unreachable",
  last_failure_at: "2026-12-01T10:05:00Z",
  // No zone, so it is a local time and reads the same everywhere.
  retry_at: "2026-12-01T10:05:30",
};
const OFF_SELF_HOSTED: EmbeddingModelSettings = {
  ...NOT_SET_UP,
  model: "ollama/nomic-embed-text",
  api_base: "http://ollama.lan:11434",
};

const PASSED: EmbeddingTestResult = { ok: true, ms: 120, dimensions: 16, reason: null };
const FAILED: EmbeddingTestResult = { ok: false, ms: 10_000, dimensions: null, reason: "unreachable" };

const NOTICE =
  "The text of every knowledge base entry, and every search an agent makes, is sent to this model's provider, " +
  "for every server group.";
const BACKGROUND = ["/embedding-model", { background: true }];

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

function mockApi(settings: EmbeddingModelSettings, test: () => Promise<unknown> = async () => PASSED) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path === "/embedding-model/test" && init?.method === "POST") return test();
    if (path === "/embedding-model" && !init?.method) return settings;
    throw new Error(`unexpected ${path}`);
  });
}

async function card() {
  return within(
    (await screen.findByRole("heading", { name: "Embedding model" })).closest("[data-slot=card]") as HTMLElement,
  );
}

function backgroundReads(): number {
  return vi.mocked(apiFetch).mock.calls.filter(([, init]) => init?.background).length;
}

describe("EmbeddingModelPage", () => {
  it("says agents search by words alone and offers to set the model up when there is none", async () => {
    mockApi(NOT_SET_UP);
    render(<EmbeddingModelPage />);

    const c = await card();
    expect(await c.findByText("Not set up")).toBeInTheDocument();
    expect(c.getByText("Agents search the knowledge base by words alone.")).toBeInTheDocument();
    expect(c.getByRole("button", { name: "Set up" })).toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Test" })).not.toBeInTheDocument();
    expect(c.queryByText("Entries ready")).not.toBeInTheDocument();
    expect(c.queryByText(NOTICE)).not.toBeInTheDocument();
  });

  it("shows the model, the saved key, the entries ready and the notice when it is on", async () => {
    mockApi(PREPARING);
    render(<EmbeddingModelPage />);

    const c = await card();
    expect(await c.findByText("On")).toBeInTheDocument();
    expect(c.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Set up" })).not.toBeInTheDocument();
    expect(c.getByText("Model").nextElementSibling).toHaveTextContent("openai/text-embedding-3-small");
    expect(c.getByText("API base").nextElementSibling).toHaveTextContent("Provider's own");
    expect(c.getByText("Model key").nextElementSibling).toHaveTextContent("Saved, changed 2 hours ago");
    expect(c.getByText("Entries ready").nextElementSibling).toHaveTextContent("2 of 5");
    expect(c.getByText(NOTICE).closest("[data-slot=alert]")).toHaveClass("border-amber");
    expect(c.getByRole("button", { name: "Test" })).toBeEnabled();
    expect(c.queryByText(/Next try/)).not.toBeInTheDocument();
    expect(c.queryByText("Agents search the knowledge base by words alone.")).not.toBeInTheDocument();
  });

  it("shows why the model fails and when it is tried again", async () => {
    mockApi(FAILING);
    render(<EmbeddingModelPage />);

    const c = await card();
    expect(await c.findByText("Failing")).toBeInTheDocument();
    expect(c.queryByText("On")).not.toBeInTheDocument();
    expect(c.getByText(/^The model could not be reached\./)).toHaveTextContent(
      "The model could not be reached. Next try at 10:05:30.",
    );
    expect(c.getByText("Entries ready").nextElementSibling).toHaveTextContent("2 of 5");
  });

  it("shows no next try when none is planned, and a sentence for a reason it does not know", async () => {
    mockApi({ ...FAILING, last_failure: "something_new", retry_at: null });
    render(<EmbeddingModelPage />);

    const c = await card();
    expect(await c.findByText("The model could not be asked.")).toBeInTheDocument();
    expect(c.queryByText(/Next try/)).not.toBeInTheDocument();
  });

  it("shows Off, the API base and no failure when the model is switched off", async () => {
    mockApi({ ...OFF_SELF_HOSTED, last_failure: "unreachable", retry_at: "2026-12-01T10:05:30" });
    render(<EmbeddingModelPage />);

    const c = await card();
    expect(await c.findByText("Off")).toBeInTheDocument();
    expect(c.getByText("API base").nextElementSibling).toHaveTextContent("http://ollama.lan:11434");
    expect(c.getByText("Model key").nextElementSibling).toHaveTextContent("None");
    expect(c.queryByText(/could not be reached/)).not.toBeInTheDocument();
    expect(c.queryByText(/Next try/)).not.toBeInTheDocument();
  });

  it("shows the time and how many numbers came back after a passed Test", async () => {
    mockApi(ON);
    render(<EmbeddingModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    expect(await c.findByText("Answered in 120 ms with 16 numbers.")).toHaveAttribute("aria-live", "polite");
    expect(apiFetch).toHaveBeenCalledWith("/embedding-model/test", { method: "POST" });
  });

  it("shows why the model gave no numbers after a failed Test", async () => {
    mockApi(ON, async () => FAILED);
    render(<EmbeddingModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    const line = await c.findByText("The model could not be reached.");
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).toHaveClass("text-pink-ink");
  });

  it("shows the error's message when the Test is refused", async () => {
    mockApi(ON, async () => {
      throw new ApiError(409, "embedding_model_not_set_up");
    });
    render(<EmbeddingModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    expect(await c.findByText("Set up the embedding model first.")).toHaveAttribute("aria-live", "polite");
  });

  it("closes the dialog, reloads and clears the Test line after a save", async () => {
    let settings = ON;
    vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/embedding-model/test") return PASSED;
      if (path === "/embedding-model" && init?.method === "PUT") settings = OFF_SELF_HOSTED;
      return settings;
    });
    render(<EmbeddingModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));
    expect(await c.findByText(/Answered in 120 ms/)).toBeInTheDocument();
    await user.click(c.getByRole("button", { name: "Edit" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save" }));

    expect(await c.findByText("Off")).toBeInTheDocument();
    expect(c.queryByText(/Answered in 120 ms/)).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("reads the settings again every 5 seconds in the background until every entry is ready", async () => {
    vi.useFakeTimers();
    let settings = PREPARING;
    vi.mocked(apiFetch).mockImplementation(async () => settings);
    render(<EmbeddingModelPage />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(vi.mocked(apiFetch).mock.calls[0]).toEqual(["/embedding-model"]);
    expect(screen.getByText("2 of 5")).toBeInTheDocument();
    const before = backgroundReads();

    settings = { ...ON, ready: 4 };
    await act(() => vi.advanceTimersByTimeAsync(4_999));
    expect(backgroundReads()).toBe(before);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(backgroundReads()).toBe(before + 1);
    expect(vi.mocked(apiFetch).mock.lastCall).toEqual(BACKGROUND);
    expect(screen.getByText("4 of 5")).toBeInTheDocument();

    settings = ON;
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText("5 of 5")).toBeInTheDocument();
    const done = backgroundReads();
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(backgroundReads()).toBe(done);
  });

  it("goes on reading after a failed read, and clears the error with the next answer", async () => {
    vi.useFakeTimers();
    let answer = async (): Promise<EmbeddingModelSettings> => PREPARING;
    vi.mocked(apiFetch).mockImplementation(() => answer());
    render(<EmbeddingModelPage />);
    await act(() => vi.advanceTimersByTimeAsync(0));

    answer = async () => {
      throw new ApiError(0, "unreachable");
    };
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText(messageFor("unreachable"))).toBeInTheDocument();
    expect(screen.getByText("2 of 5")).toBeInTheDocument();

    answer = async () => ON;
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText("5 of 5")).toBeInTheDocument();
    expect(screen.queryByText(messageFor("unreachable"))).not.toBeInTheDocument();
  });

  it("does not read again while the model is off", async () => {
    vi.useFakeTimers();
    mockApi({ ...OFF_SELF_HOSTED, ready: 2 });
    render(<EmbeddingModelPage />);
    await act(() => vi.advanceTimersByTimeAsync(30_000));

    expect(screen.getByText("2 of 5")).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledTimes(1);
  });

  it("drops the late answer of a read that a save has overtaken", async () => {
    vi.useFakeTimers();
    let answer = async (): Promise<EmbeddingModelSettings> => PREPARING;
    vi.mocked(apiFetch).mockImplementation(() => answer());
    render(<EmbeddingModelPage />);
    await act(() => vi.advanceTimersByTimeAsync(0));

    let late: (settings: EmbeddingModelSettings) => void = () => {};
    answer = () => new Promise((resolve) => (late = resolve));
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    answer = async () => OFF_SELF_HOSTED;
    act(() => screen.getByRole("button", { name: "Edit" }).click());
    act(() => screen.getByRole("button", { name: "Save" }).click());
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("Off")).toBeInTheDocument();

    // With every entry ready, no further read would correct it.
    late(ON);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("Off")).toBeInTheDocument();
  });
});
