/** How long the object URL lives: some browsers start the download after click() returns. */
const REVOKE_AFTER_MS = 10_000;

/** Saves a Blob as a download named `name`, through an anchor to its object URL. */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  // Revoking at once could cancel a download that has not started yet.
  setTimeout(() => URL.revokeObjectURL(url), REVOKE_AFTER_MS);
}
