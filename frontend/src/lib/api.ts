import { goTo } from "@/lib/auth/navigate";

/** A refused or failed API call: the HTTP status (0 when the server did not answer) and the reason. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    /** The refusal's whole JSON body, such as the protected `member` of a 409, or `{}` when it was not an object. */
    readonly body: Record<string, unknown> = {},
  ) {
    super(`${status} ${detail}`);
    this.name = "ApiError";
  }
}

/** The pages where a person is not signed in yet, so a signed-out answer must not send them to sign-in. */
const SIGN_IN_PAGES = ["/login", "/setup", "/invite"];

type SendOptions = { method?: string; body?: unknown; raw?: Blob; background?: boolean };

/** Sends the request and returns the answer as it is; a failed fetch throws `ApiError(0, "unreachable")`. */
async function send(path: string, options: SendOptions): Promise<Response> {
  const { body, raw } = options;
  const hasBody = body !== undefined || raw !== undefined;
  const headers: Record<string, string> = {};
  if (raw !== undefined) headers["content-type"] = "application/octet-stream";
  else if (hasBody) headers["content-type"] = "application/json";
  if (options.background) headers["x-megoo-background"] = "1";
  try {
    return await fetch(`/api${path}`, {
      method: options.method ?? (hasBody ? "POST" : "GET"),
      credentials: "same-origin",
      headers: Object.keys(headers).length > 0 ? headers : undefined,
      body: raw ?? (body !== undefined ? JSON.stringify(body) : undefined),
    });
  } catch {
    throw new ApiError(0, "unreachable");
  }
}

/** Throws the `ApiError` of a refusal, and sends a signed-out person outside the sign-in pages to sign-in. */
async function refuse(response: Response): Promise<never> {
  const json: unknown = await response.json().catch(() => null);
  const raw = (json as { detail?: unknown } | null)?.detail;
  const detail = typeof raw === "string" ? raw : "invalid";
  const { pathname, search } = window.location;
  if (response.status === 401 && detail === "not_signed_in" && !SIGN_IN_PAGES.includes(pathname)) {
    goTo("/login?next=" + encodeURIComponent(pathname + search));
  }
  const fields = json !== null && typeof json === "object" && !Array.isArray(json) ? json : {};
  throw new ApiError(response.status, detail, fields as Record<string, unknown>);
}

/**
 * Calls `/api${path}` from the browser and returns its JSON (undefined on a 204).
 * A body is sent as JSON, and a `raw` Blob as it is, with POST unless another method is given. A refusal throws
 * `ApiError`. A signed-out answer outside the sign-in pages also sends the person to sign-in.
 * `background` marks an automatic re-read: the backend does not count it as activity, so it never keeps an idle
 * session alive.
 */
export async function apiFetch<T>(path: string, options: SendOptions = {}): Promise<T> {
  const response = await send(path, options);
  if (!response.ok) return refuse(response);
  if (response.status === 204) return undefined as T;
  return (await response.json().catch(() => null)) as T;
}

/** The file name of a Content-Disposition: its `filename*=UTF-8''…` decoded, or else its `filename="…"`. */
function fileName(disposition: string | null): string | null {
  if (disposition === null) return null;
  const encoded = /filename\*\s*=\s*UTF-8''([^;\s]+)/i.exec(disposition);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1]);
    } catch {
      // A malformed encoding falls back to the plain name.
    }
  }
  const plain = /filename\s*=\s*"([^"]*)"/i.exec(disposition);
  return plain ? plain[1] : null;
}

/** Calls `/api${path}` and returns its body as a Blob with the file name of its Content-Disposition. */
export async function apiDownload(path: string, options: { method?: string; body?: unknown } = {}):
  Promise<{ blob: Blob; name: string | null }> {
  const response = await send(path, options);
  if (!response.ok) return refuse(response);
  return { blob: await response.blob(), name: fileName(response.headers.get("content-disposition")) };
}
