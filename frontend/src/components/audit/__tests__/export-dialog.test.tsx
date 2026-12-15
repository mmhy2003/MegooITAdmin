import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ExportDialog } from "@/components/audit/export-dialog";
import { ApiError } from "@/lib/api";
import type { ExportFormat } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";
import { saveBlob } from "@/lib/save-blob";

type Exported = { blob: Blob; name: string };
type Body = { format: ExportFormat; reason: string | null };

const api = vi.hoisted(() => ({
  exportEvents: vi.fn<(q: URLSearchParams, body: Body) => Promise<Exported>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));
vi.mock("@/lib/save-blob");

const NAME = "audit-export-20261215T120000Z-0a1b2c3d.zip";
const BLOB = new Blob(["zip"], { type: "application/zip" });

beforeEach(() => {
  api.exportEvents.mockReset().mockResolvedValue({ blob: BLOB, name: NAME });
  vi.mocked(saveBlob).mockReset();
});

function renderDialog(query = () => new URLSearchParams("actor_type=agent")) {
  return render(<ExportDialog open onOpenChange={vi.fn()} query={query} />);
}

describe("ExportDialog", () => {
  it("offers JSON Lines by default, and the note on what the export holds", () => {
    renderDialog();
    expect(screen.getByRole("radio", { name: "JSON Lines" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "CSV" })).not.toBeChecked();
    expect(screen.getByRole("textbox", { name: /Reason/ })).toHaveAttribute("maxLength", "500");
    expect(screen.getByText(
      "The export holds the events these filters find, oldest first, at most 100,000. "
      + "A larger search is refused: narrow the filters.",
    )).toBeInTheDocument();
  });

  it("sends the query, CSV and the typed reason", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(screen.getByRole("radio", { name: "CSV" }));
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "  Quarterly review  ");
    await user.click(screen.getByRole("button", { name: "Export" }));
    expect(api.exportEvents).toHaveBeenCalledTimes(1);
    const [q, body] = api.exportEvents.mock.calls[0];
    expect(q.toString()).toBe("actor_type=agent");
    expect(body).toEqual({ format: "csv", reason: "Quarterly review" });
  });

  it("sends an empty reason as null", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "   ");
    await user.click(screen.getByRole("button", { name: "Export" }));
    expect(api.exportEvents.mock.calls[0][1]).toEqual({ format: "jsonl", reason: null });
  });

  it("asks for the query when the export starts", async () => {
    const user = userEvent.setup();
    const query = vi.fn(() => new URLSearchParams("q=x"));
    renderDialog(query);
    expect(query).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Export" }));
    expect(query).toHaveBeenCalledTimes(1);
  });

  it("shows that the export is being prepared while it is", async () => {
    const user = userEvent.setup();
    let finish: (v: Exported) => void = () => {};
    api.exportEvents.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    renderDialog();
    await user.click(screen.getByRole("button", { name: "Export" }));
    expect(screen.getByRole("button", { name: "Preparing the export…" })).toBeDisabled();
    finish({ blob: BLOB, name: NAME });
    expect(await screen.findByText(`Saved ${NAME}.`)).toBeInTheDocument();
  });

  it("saves the package once under its name, then offers Close", async () => {
    const user = userEvent.setup();
    const onOpenChange = vi.fn();
    render(<ExportDialog open onOpenChange={onOpenChange} query={() => new URLSearchParams()} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    expect(await screen.findByText(`Saved ${NAME}.`)).toBeInTheDocument();
    expect(saveBlob).toHaveBeenCalledTimes(1);
    expect(saveBlob).toHaveBeenCalledWith(BLOB, NAME);
    expect(screen.queryByRole("button", { name: "Export" })).not.toBeInTheDocument();
    // The footer's Close, then the dialog's corner one.
    const close = screen.getAllByRole("button", { name: "Close" });
    expect(close).toHaveLength(2);
    await user.click(close[0]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it.each(["export_too_large", "signing_unavailable", "audit_busy", "bad_range"])(
    "shows the %s refusal and lets the person export again",
    async (detail) => {
      const user = userEvent.setup();
      api.exportEvents.mockRejectedValueOnce(new ApiError(detail === "bad_range" ? 422 : 503, detail));
      renderDialog();
      await user.click(screen.getByRole("button", { name: "Export" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(messageFor(detail));
      expect(saveBlob).not.toHaveBeenCalled();
      const again = screen.getByRole("button", { name: "Export" });
      expect(again).toBeEnabled();
      await user.click(again);
      expect(await screen.findByText(`Saved ${NAME}.`)).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    },
  );

  it("starts afresh when it is opened again", async () => {
    const user = userEvent.setup();
    const query = () => new URLSearchParams();
    const { rerender } = render(<ExportDialog open onOpenChange={vi.fn()} query={query} />);
    await user.click(screen.getByRole("radio", { name: "CSV" }));
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "audit");
    await user.click(screen.getByRole("button", { name: "Export" }));
    await screen.findByText(`Saved ${NAME}.`);
    rerender(<ExportDialog open={false} onOpenChange={vi.fn()} query={query} />);
    rerender(<ExportDialog open onOpenChange={vi.fn()} query={query} />);
    expect(screen.queryByText(`Saved ${NAME}.`)).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "JSON Lines" })).toBeChecked();
    expect(screen.getByRole("textbox", { name: /Reason/ })).toHaveValue("");
    expect(screen.getByRole("button", { name: "Export" })).toBeEnabled();
  });
});
