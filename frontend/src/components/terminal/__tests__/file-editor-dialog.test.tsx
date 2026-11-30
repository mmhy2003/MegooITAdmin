import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FileEditorDialog } from "@/components/terminal/file-editor-dialog";
import { ApiError } from "@/lib/api";
import { readText, saveText, type TextFile } from "@/lib/terminal/files";

vi.mock("@/lib/terminal/files", async (orig) => ({
  ...(await orig<typeof import("@/lib/terminal/files")>()),
  readText: vi.fn(),
  saveText: vi.fn(),
}));

const PATH = "/home/ops/app.conf";
const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

function text(content: string, sha256 = SHA_A): TextFile {
  return { path: PATH, content, size: new TextEncoder().encode(content).length, sha256, modified: null };
}

function show() {
  const onClose = vi.fn();
  const onSaved = vi.fn();
  const onDownload = vi.fn();
  render(<FileEditorDialog sessionId="s-1" path={PATH} onClose={onClose} onSaved={onSaved} onDownload={onDownload} />);
  return { onClose, onSaved, onDownload };
}

function box(): HTMLTextAreaElement {
  return screen.getByRole("textbox", { name: "Content of app.conf" }) as HTMLTextAreaElement;
}

beforeEach(() => {
  vi.mocked(readText).mockReset();
  vi.mocked(saveText).mockReset();
});

describe("FileEditorDialog", () => {
  it("shows Loading… and then the file, with its line endings, size and encoding", async () => {
    let resolve!: (t: TextFile) => void;
    vi.mocked(readText).mockReturnValue(new Promise((r) => (resolve = r)));
    show();

    expect(screen.getByRole("dialog")).toHaveTextContent("Loading…");
    resolve(text("port = 80\n"));

    expect(await screen.findByRole("textbox", { name: "Content of app.conf" })).toHaveValue("port = 80\n");
    expect(readText).toHaveBeenCalledWith("s-1", PATH);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("LF");
    expect(dialog).toHaveTextContent("UTF-8");
    expect(dialog).toHaveTextContent("10 B");
    expect(box()).toHaveAttribute("spellcheck", "false");
  });

  it("keeps Save disabled until the text changes, then saves it with the hash it opened with", async () => {
    vi.mocked(readText).mockResolvedValue(text("port = 80\n"));
    vi.mocked(saveText).mockResolvedValue({ path: PATH, size: 11, sha256: SHA_B, modified: null });
    const { onSaved } = show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    await userEvent.clear(box());
    await userEvent.type(box(), "port = 443");
    await userEvent.click(save);

    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(saveText).toHaveBeenCalledWith("s-1", {
      path: PATH,
      content: "port = 443",
      expected_sha256: SHA_A,
      overwrite: false,
    });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("expects the new hash on the next save", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    vi.mocked(saveText).mockResolvedValue({ path: PATH, size: 2, sha256: SHA_B, modified: null });
    show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });

    await userEvent.type(box(), "b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveText).toHaveBeenCalledTimes(1));
    await userEvent.type(box(), "c");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saveText).toHaveBeenCalledTimes(2));
    expect(vi.mocked(saveText).mock.calls[1][1]).toMatchObject({ content: "abc", expected_sha256: SHA_B });
  });

  it("keeps CRLF line endings: shown with LF, saved with CRLF", async () => {
    vi.mocked(readText).mockResolvedValue(text("one\r\ntwo\r\n"));
    vi.mocked(saveText).mockResolvedValue({ path: PATH, size: 15, sha256: SHA_B, modified: null });
    show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });

    expect(box()).toHaveValue("one\ntwo\n");
    expect(screen.getByRole("dialog")).toHaveTextContent("CRLF");
    await userEvent.type(box(), "three\n");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saveText).toHaveBeenCalledOnce());
    expect(vi.mocked(saveText).mock.calls[0][1].content).toBe("one\r\ntwo\r\nthree\r\n");
  });

  it("on a change on the server, offers Overwrite, which saves over it", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    vi.mocked(saveText)
      .mockRejectedValueOnce(new ApiError(409, "changed_on_server"))
      .mockResolvedValueOnce({ path: PATH, size: 2, sha256: SHA_B, modified: null });
    const { onSaved } = show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    await userEvent.type(box(), "b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This file changed on the server since you opened it");
    await userEvent.click(screen.getByRole("button", { name: "Overwrite" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(vi.mocked(saveText).mock.calls[1][1]).toEqual({
      path: PATH,
      content: "ab",
      expected_sha256: SHA_A,
      overwrite: true,
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("on a change on the server, Reload reads the file again and drops the edits", async () => {
    vi.mocked(readText).mockResolvedValueOnce(text("a")).mockResolvedValueOnce(text("server", SHA_B));
    vi.mocked(saveText).mockRejectedValue(new ApiError(409, "changed_on_server"));
    show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    await userEvent.type(box(), "b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("alert");

    await userEvent.click(screen.getByRole("button", { name: "Reload" }));

    await waitFor(() => expect(box()).toHaveValue("server"));
    expect(readText).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("treats no_change as saved", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    vi.mocked(saveText).mockRejectedValue(new ApiError(409, "no_change"));
    show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    await userEvent.type(box(), "b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows another refusal of a save", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    vi.mocked(saveText).mockRejectedValue(new ApiError(403, "permission_denied"));
    show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    await userEvent.type(box(), "b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This account may not do this here.");
  });

  it("closes at once without edits", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    const { onClose } = show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });

    await userEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(onClose).toHaveBeenCalledOnce();
  });

  it("asks before closing with unsaved edits: Keep editing stays, Discard closes", async () => {
    vi.mocked(readText).mockResolvedValue(text("a"));
    const { onClose } = show();
    await screen.findByRole("textbox", { name: "Content of app.conf" });
    await userEvent.type(box(), "b");

    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toHaveTextContent("Discard your changes?");
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.queryByText("Discard your changes?")).not.toBeInTheDocument();
    expect(box()).toHaveValue("ab");

    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it.each([
    [415, "not_text", "This file is not text"],
    [413, "too_large", "larger than the limit"],
  ])("offers a download when the file is %s %s", async (status, detail, reason) => {
    vi.mocked(readText).mockRejectedValue(new ApiError(status, detail));
    const { onDownload } = show();

    const dialog = await screen.findByText("This file cannot be edited here");
    expect(dialog.closest("[role=dialog]")).toHaveTextContent(reason);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Download" }));

    expect(onDownload).toHaveBeenCalledWith(PATH);
  });

  it("shows another refusal of the load", async () => {
    vi.mocked(readText).mockRejectedValue(new ApiError(404, "no_such_file"));
    show();

    expect(await screen.findByRole("alert")).toHaveTextContent("It does not exist any more.");
    expect(screen.queryByRole("button", { name: "Download" })).not.toBeInTheDocument();
  });
});
