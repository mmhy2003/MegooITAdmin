import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteDialog, RenameDialog, ReplaceDialog } from "@/components/terminal/file-dialogs";
import { ApiError } from "@/lib/api";
import { deleteFile, type FileEntry, renameFile } from "@/lib/terminal/files";

vi.mock("@/lib/terminal/files", async (orig) => ({
  ...(await orig<typeof import("@/lib/terminal/files")>()),
  renameFile: vi.fn(),
  deleteFile: vi.fn(),
}));

function entry(name: string, kind: FileEntry["kind"] = "file"): FileEntry {
  return {
    name,
    kind,
    size: kind === "file" ? 120 : null,
    modified: null,
    mode: null,
    link_target: null,
    target_kind: null,
    broken_name: false,
  };
}

beforeEach(() => {
  vi.mocked(renameFile).mockReset();
  vi.mocked(deleteFile).mockReset();
});

describe("RenameDialog", () => {
  function show(path = "/home/ops/notes.txt") {
    const onDone = vi.fn();
    const onClose = vi.fn();
    render(<RenameDialog sessionId="s-1" path={path} onDone={onDone} onClose={onClose} />);
    return { onDone, onClose, field: screen.getByLabelText("Name") as HTMLInputElement };
  }

  it("prefills the name, selected up to its extension", async () => {
    const { field } = show();

    expect(field).toHaveValue("notes.txt");
    await waitFor(() => expect(field).toHaveFocus());
    expect([field.selectionStart, field.selectionEnd]).toEqual([0, 5]);
  });

  it("selects the whole name without an extension", async () => {
    const { field } = show("/home/ops/.bashrc");

    await waitFor(() => expect(field).toHaveFocus());
    expect([field.selectionStart, field.selectionEnd]).toEqual([0, 7]);
  });

  it("renames in the same folder", async () => {
    vi.mocked(renameFile).mockResolvedValue({ path: "/home/ops/notes.txt", new_path: "/home/ops/todo.txt" });
    const { onDone, field } = show();

    await userEvent.clear(field);
    await userEvent.type(field, "todo.txt");
    await userEvent.click(screen.getByRole("button", { name: "Rename" }));

    await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
    expect(renameFile).toHaveBeenCalledWith("s-1", "/home/ops/notes.txt", "/home/ops/todo.txt");
  });

  it("refuses a name with a slash before asking the server", async () => {
    const { onDone, field } = show();

    await userEvent.clear(field);
    await userEvent.type(field, "../todo.txt");
    await userEvent.click(screen.getByRole("button", { name: "Rename" }));

    expect(screen.getByRole("dialog")).toHaveTextContent("Enter a name without /");
    expect(renameFile).not.toHaveBeenCalled();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("says a rename never replaces a file", async () => {
    vi.mocked(renameFile).mockRejectedValue(new ApiError(409, "exists"));
    const { onDone, field } = show();

    await userEvent.type(field, "x");
    await userEvent.click(screen.getByRole("button", { name: "Rename" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A file with this name exists. Renaming never replaces it.",
    );
    expect(onDone).not.toHaveBeenCalled();
  });

  it("shows another refusal", async () => {
    vi.mocked(renameFile).mockRejectedValue(new ApiError(502, "hash_failed"));
    const { field } = show();

    await userEvent.type(field, "x");
    await userEvent.click(screen.getByRole("button", { name: "Rename" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Its hash could not be computed");
  });

  it("cancels", async () => {
    const { onClose } = show();

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(renameFile).not.toHaveBeenCalled();
  });
});

describe("DeleteDialog", () => {
  function show(target: FileEntry) {
    const onDone = vi.fn();
    const onClose = vi.fn();
    render(<DeleteDialog sessionId="s-1" entry={target} folder="/home/ops" onDone={onDone} onClose={onClose} />);
    return { onDone, onClose };
  }

  it("deletes a file, saying its hash is recorded first", async () => {
    vi.mocked(deleteFile).mockResolvedValue({ path: "/home/ops/notes.txt" });
    const { onDone } = show(entry("notes.txt"));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("notes.txt");
    expect(dialog).toHaveTextContent("Its SHA-256 is computed and recorded first.");

    await userEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
    expect(deleteFile).toHaveBeenCalledWith("s-1", "/home/ops/notes.txt");
  });

  it("says only an empty folder can be deleted, and shows the refusal", async () => {
    vi.mocked(deleteFile).mockRejectedValue(new ApiError(409, "not_empty"));
    const { onDone } = show(entry("logs", "folder"));
    expect(screen.getByRole("dialog")).toHaveTextContent("Only an empty folder can be deleted");

    await userEvent.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Only an empty folder can be deleted.");
    expect(onDone).not.toHaveBeenCalled();
  });

  it("shows a refusal", async () => {
    vi.mocked(deleteFile).mockRejectedValue(new ApiError(403, "permission_denied"));
    show(entry("notes.txt"));

    await userEvent.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This account may not do this here.");
  });

  it("cancels", async () => {
    const { onClose } = show(entry("notes.txt"));

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(deleteFile).not.toHaveBeenCalled();
  });
});

describe("ReplaceDialog", () => {
  function show() {
    const onReplace = vi.fn();
    const onClose = vi.fn();
    render(<ReplaceDialog name="notes.txt" onReplace={onReplace} onClose={onClose} />);
    return { onReplace, onClose };
  }

  it("asks, and replaces", async () => {
    const { onReplace, onClose } = show();
    expect(screen.getByRole("dialog")).toHaveTextContent("notes.txt exists here. Replace it?");

    await userEvent.click(screen.getByRole("button", { name: "Replace" }));

    expect(onReplace).toHaveBeenCalledOnce();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("cancels", async () => {
    const { onReplace, onClose } = show();

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(onReplace).not.toHaveBeenCalled();
  });
});
