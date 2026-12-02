import type { DisplayLike } from "@/lib/desktop/session";

/** A display of a fixed size whose element and scale tests read. */
export class StubDisplay implements DisplayLike {
  element = document.createElement("div");
  scaled = 1;
  onresize: DisplayLike["onresize"] = null;

  constructor(
    public width = 1024,
    public height = 768,
  ) {}

  getElement(): HTMLDivElement {
    return this.element as HTMLDivElement;
  }

  getWidth(): number {
    return this.width;
  }

  getHeight(): number {
    return this.height;
  }

  scale(scale: number): void {
    this.scaled = scale;
  }
}

/**
 * Stands in for `Guacamole.SessionRecording`: it keeps what it was given and what was asked of it, and the test
 * drives its loading with progress(), load() and fail().
 */
export class StubSessionRecording {
  static instances: StubSessionRecording[] = [];

  display = new StubDisplay();
  playing = false;
  aborted = false;
  position = 0;
  duration = 0;
  onload: (() => void) | null = null;
  onerror: ((message: string) => void) | null = null;
  onprogress: ((duration: number, parsedSize: number) => void) | null = null;
  onplay: (() => void) | null = null;
  onpause: (() => void) | null = null;
  onseek: ((position: number, current: number, total: number) => void) | null = null;

  constructor(public source: Blob) {
    StubSessionRecording.instances.push(this);
  }

  getDisplay(): StubDisplay {
    return this.display;
  }

  isPlaying(): boolean {
    return this.playing;
  }

  getPosition(): number {
    return this.position;
  }

  getDuration(): number {
    return this.duration;
  }

  play(): void {
    this.playing = true;
    this.onplay?.();
  }

  pause(): void {
    if (!this.playing) return;
    this.playing = false;
    this.onpause?.();
  }

  seek(position: number, callback?: () => void): void {
    this.position = position;
    this.onseek?.(position, 0, 0);
    callback?.();
  }

  abort(): void {
    this.aborted = true;
  }

  progress(duration: number): void {
    this.duration = duration;
    this.onprogress?.(duration, 0);
  }

  load(): void {
    this.onload?.();
  }

  fail(): void {
    this.onerror?.("broken");
  }
}
