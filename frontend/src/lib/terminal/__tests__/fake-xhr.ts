type ProgressListener = (e: { loaded: number; total: number; lengthComputable: boolean }) => void;

/** A stand-in for XMLHttpRequest: it records what it is given, and the test plays the server. */
export class FakeXhr {
  /** Every request made since the last `reset()`, in order. */
  static made: FakeXhr[] = [];

  static reset(): void {
    FakeXhr.made = [];
  }

  method = "";
  url = "";
  body: unknown = null;
  withCredentials = false;
  status = 0;
  responseText = "";
  aborted = false;
  upload: { onprogress: ProgressListener | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;

  constructor() {
    FakeXhr.made.push(this);
  }

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  send(body: unknown): void {
    this.body = body;
  }

  abort(): void {
    this.aborted = true;
    this.onabort?.();
  }

  progress(loaded: number, total: number): void {
    this.upload.onprogress?.({ loaded, total, lengthComputable: true });
  }

  respond(status: number, body: unknown): void {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}
