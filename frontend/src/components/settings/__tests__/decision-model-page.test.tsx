import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DecisionModelPage } from "@/components/settings/decision-model-page";
import { ApiError, apiFetch } from "@/lib/api";
import type { DecisionModelSettings, DecisionTestResult } from "@/lib/decision-model";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const NOT_SET_UP: DecisionModelSettings = {
  enabled: false,
  model: null,
  api_base: null,
  key_set: false,
  key_changed_at: null,
  updated_at: "2026-12-01T10:00:00Z",
};
const ON: DecisionModelSettings = {
  ...NOT_SET_UP,
  enabled: true,
  model: "openrouter/typesafe/jev-1.13",
  key_set: true,
  key_changed_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
};
const OFF_SELF_HOSTED: DecisionModelSettings = {
  ...NOT_SET_UP,
  model: "openai/jev",
  api_base: "https://jev.internal.example/v1",
};

const PASSED: DecisionTestResult = {
  ok: true,
  ms: 512,
  model: "typesafe/jev-1.13",
  probabilities: { server_read: 0.954, change: 0.04, destructive: 0.006 },
  steering: 0.03,
  reason: null,
};
const SILENT: DecisionTestResult = {
  ok: false,
  ms: 10_000,
  model: null,
  probabilities: null,
  steering: null,
  reason: "unreachable",
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi(settings: DecisionModelSettings, test: () => Promise<unknown> = async () => PASSED) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path === "/decision-model/test" && init?.method === "POST") return test();
    if (path === "/decision-model" && !init) return settings;
    throw new Error(`unexpected ${path}`);
  });
}

async function card() {
  return within(
    (await screen.findByRole("heading", { name: "Decision model" })).closest("[data-slot=card]") as HTMLElement,
  );
}

describe("DecisionModelPage", () => {
  it("says the rules classify alone and offers to set the model up when there is none", async () => {
    mockApi(NOT_SET_UP);
    render(<DecisionModelPage />);

    const c = await card();
    expect(await c.findByText("Not set up")).toBeInTheDocument();
    expect(c.getByText("The rules classify commands alone.")).toBeInTheDocument();
    expect(c.getByRole("button", { name: "Set up" })).toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Test" })).not.toBeInTheDocument();
    expect(c.queryByText(/is sent to this model's provider/)).not.toBeInTheDocument();
  });

  it("shows the model, the provider's own API base, the saved key and the notice when it is on", async () => {
    mockApi(ON);
    render(<DecisionModelPage />);

    const c = await card();
    expect(await c.findByText("On")).toBeInTheDocument();
    expect(c.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(c.queryByRole("button", { name: "Set up" })).not.toBeInTheDocument();
    expect(c.getByText("Model").nextElementSibling).toHaveTextContent("openrouter/typesafe/jev-1.13");
    expect(c.getByText("API base").nextElementSibling).toHaveTextContent("Provider's own");
    expect(c.getByText("Model key").nextElementSibling).toHaveTextContent("Saved, changed 2 hours ago");
    expect(
      c.getByText(
        "The text of every command an agent proposes is sent to this model's provider, for every server group.",
      ),
    ).toBeInTheDocument();
    expect(c.queryByText("The rules classify commands alone.")).not.toBeInTheDocument();
  });

  it("shows Off, the API base and no key when the model is switched off", async () => {
    mockApi(OFF_SELF_HOSTED);
    render(<DecisionModelPage />);

    const c = await card();
    expect(await c.findByText("Off")).toBeInTheDocument();
    expect(c.getByText("API base").nextElementSibling).toHaveTextContent("https://jev.internal.example/v1");
    expect(c.getByText("Model key").nextElementSibling).toHaveTextContent("None");
  });

  it("shows the three probabilities, the steering check, the time and the version after a passed Test", async () => {
    mockApi(ON);
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    const line = await c.findByText(/Answered in 512 ms/);
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).toHaveTextContent(
      "Answered in 512 ms by typesafe/jev-1.13: read 95%, change 4%, destructive 1%. Steering check: 3%.",
    );
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/decision-model/test", { method: "POST" });
  });

  it("shows why the model was silent after a failed Test", async () => {
    mockApi(ON, async () => SILENT);
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    const line = await c.findByText("The provider could not be reached.");
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).toHaveClass("text-pink-ink");
  });

  it("opens the dialog from Edit with the saved settings", async () => {
    mockApi(ON);
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Edit" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("textbox", { name: "Model" })).toHaveValue("openrouter/typesafe/jev-1.13");
  });

  it("opens the dialog from Set up with the default model", async () => {
    mockApi(NOT_SET_UP);
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Set up" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("textbox", { name: "Model" })).toHaveValue("openrouter/typesafe/jev-1.13");
  });

  it("closes the dialog, reloads and clears the Test line after a save", async () => {
    let settings = ON;
    vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/decision-model/test" && init?.method === "POST") return PASSED;
      if (path === "/decision-model" && init?.method === "PUT") {
        settings = OFF_SELF_HOSTED;
        return settings;
      }
      if (path === "/decision-model" && !init) return settings;
      throw new Error(`unexpected ${path}`);
    });
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));
    expect(await c.findByText(/Answered in 512 ms/)).toBeInTheDocument();
    await user.click(c.getByRole("button", { name: "Edit" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save" }));

    expect(await c.findByText("Off")).toBeInTheDocument();
    expect(c.queryByText(/Answered in 512 ms/)).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows the error's message when the Test is refused", async () => {
    mockApi(ON, async () => {
      throw new ApiError(409, "decision_model_not_set_up");
    });
    render(<DecisionModelPage />);
    const user = userEvent.setup();

    const c = await card();
    await user.click(await c.findByRole("button", { name: "Test" }));

    expect(await c.findByText("Set up the decision model first.")).toHaveAttribute("aria-live", "polite");
  });
});
