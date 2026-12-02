import { ApiError } from "@/lib/api";
import { joinPath, uploadFile, type Upload, type UploadOptions } from "@/lib/terminal/files";

/** The most transfers a terminal runs at once, as the backend's limit per session. */
export const MAX_TRANSFERS = 3;

/** Starts one upload of `file` to `path`: a terminal's Files or a desktop's shared drive. */
export type Uploader = (sessionId: string, path: string, file: Blob, options: UploadOptions) => Upload;

export type TransferState = "running" | "done" | "failed" | "cancelled";

/** One upload. `detail` is the refusal of a failed one, or `cancelled`. */
export type TransferItem = {
  id: string;
  name: string;
  path: string;
  loaded: number;
  total: number;
  state: TransferState;
  detail: string | null;
};

/**
 * The uploads of one terminal, or of one desktop's shared drive. Its session keeps them, so an upload goes on while
 * the person moves between pages. `snapshot()` is the same array until something changes, as `useSyncExternalStore`
 * needs.
 */
export class Transfers {
  readonly #sessionId: () => string | null;
  readonly #onActivity: () => void;
  readonly #uploader: Uploader;
  #items: TransferItem[] = [];
  #uploads = new Map<string, Upload>();
  #listeners = new Set<() => void>();
  #nextId = 1;

  /** `onActivity` runs on progress and when an upload ends: the backend counts both as activity. */
  constructor(sessionId: () => string | null, onActivity: () => void, uploader: Uploader = uploadFile) {
    this.#sessionId = sessionId;
    this.#onActivity = onActivity;
    this.#uploader = uploader;
  }

  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => void this.#listeners.delete(listener);
  }

  snapshot(): readonly TransferItem[] {
    return this.#items;
  }

  /**
   * Upload `file` into `folder`; `replace` replaces a file of the same name. Resolves with the item once it has
   * ended. A file over `maxBytes`, a fourth upload, or one without a live session, fails at once without asking the
   * server.
   */
  upload(file: File, folder: string, replace: boolean, maxBytes = Infinity): Promise<TransferItem> {
    const item: TransferItem = {
      id: String(this.#nextId++),
      name: file.name,
      path: joinPath(folder, file.name),
      loaded: 0,
      total: file.size,
      state: "running",
      detail: null,
    };
    const sessionId = this.#sessionId();
    const refusal =
      sessionId === null
        ? "not_live"
        : file.size > maxBytes
          ? "too_large"
          : this.#uploads.size >= MAX_TRANSFERS
            ? "too_many_transfers"
            : null;
    if (sessionId === null || refusal !== null) {
      const failed: TransferItem = { ...item, state: "failed", detail: refusal };
      this.#items = [...this.#items, failed];
      this.#changed();
      return Promise.resolve(failed);
    }

    const upload = this.#uploader(sessionId, item.path, file, {
      replace,
      onProgress: (loaded, total) => {
        this.#update(item.id, { loaded, total });
        this.#onActivity();
      },
    });
    this.#uploads.set(item.id, upload);
    this.#items = [...this.#items, item];
    this.#changed();
    return upload.promise.then(
      (done) => this.#end(item.id, { state: "done", loaded: done.size, total: done.size }),
      (error: unknown) => {
        const detail = error instanceof ApiError ? error.detail : "unreachable";
        return this.#end(item.id, { state: detail === "cancelled" ? "cancelled" : "failed", detail });
      },
    );
  }

  /** Stop a running upload; the backend removes what it received. */
  cancel(id: string): void {
    this.#uploads.get(id)?.cancel();
  }

  /** Remove an ended item from the list. */
  dismiss(id: string): void {
    if (this.#uploads.has(id)) return;
    const items = this.#items.filter((t) => t.id !== id);
    if (items.length === this.#items.length) return;
    this.#items = items;
    this.#changed();
  }

  #end(id: string, change: Partial<TransferItem>): TransferItem {
    this.#uploads.delete(id);
    this.#update(id, change);
    this.#onActivity();
    return this.#items.find((t) => t.id === id) as TransferItem;
  }

  #update(id: string, change: Partial<TransferItem>): void {
    this.#items = this.#items.map((t) => (t.id === id ? { ...t, ...change } : t));
    this.#changed();
  }

  #changed(): void {
    for (const listener of this.#listeners) listener();
  }
}
