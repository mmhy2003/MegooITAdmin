import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetViewReports, useViewReport } from "@/hooks/use-view-report";

const reportViewed = vi.hoisted(() => vi.fn<(id: string) => Promise<void>>());

vi.mock("@/lib/assistant/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/assistant/api")>()),
  reportViewed,
}));

/** An IntersectionObserver that keeps its callback and fires entries with the ratio a test gives. */
class RatioObserver {
  static instances: RatioObserver[] = [];

  readonly callback: IntersectionObserverCallback;
  readonly options: IntersectionObserverInit | undefined;
  readonly observed = new Set<Element>();

  constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    this.callback = callback;
    this.options = options;
    RatioObserver.instances.push(this);
  }

  observe(element: Element): void {
    this.observed.add(element);
  }

  unobserve(element: Element): void {
    this.observed.delete(element);
  }

  disconnect(): void {
    this.observed.clear();
  }

  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

/** Fire every observed element at the given ratio. */
function fire(ratio: number): void {
  for (const observer of RatioObserver.instances) {
    const entries = [...observer.observed].map(
      (target) => ({ target, isIntersecting: ratio > 0, intersectionRatio: ratio }) as IntersectionObserverEntry,
    );
    act(() => observer.callback(entries, observer as unknown as IntersectionObserver));
  }
}

let visibility: DocumentVisibilityState = "visible";

function setVisibility(next: DocumentVisibilityState): void {
  visibility = next;
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

function Card({ id, waiting }: { id: string; waiting: boolean }) {
  const ref = useViewReport(id, waiting);
  return <article ref={ref} />;
}

beforeEach(() => {
  resetViewReports();
  RatioObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", RatioObserver);
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  reportViewed.mockReset().mockResolvedValue(undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(document, "visibilityState");
});

describe("useViewReport", () => {
  it("watches the element with a threshold of one half", () => {
    render(<Card id="p1" waiting />);
    expect(RatioObserver.instances).toHaveLength(1);
    expect(RatioObserver.instances[0].options?.threshold).toBe(0.5);
    expect(RatioObserver.instances[0].observed.size).toBe(1);
  });

  it("reports a waiting card once it is at least half on screen", () => {
    render(<Card id="p1" waiting />);
    fire(0.3);
    expect(reportViewed).not.toHaveBeenCalled();
    fire(0.6);
    fire(0.8);
    expect(reportViewed).toHaveBeenCalledTimes(1);
    expect(reportViewed).toHaveBeenCalledWith("p1");
  });

  it("waits for a hidden tab to be shown", () => {
    visibility = "hidden";
    render(<Card id="p1" waiting />);
    fire(0.6);
    expect(reportViewed).not.toHaveBeenCalled();
    setVisibility("visible");
    expect(reportViewed).toHaveBeenCalledTimes(1);
  });

  it("does not report on show when the card left the screen while hidden", () => {
    visibility = "hidden";
    render(<Card id="p1" waiting />);
    fire(0.6);
    fire(0);
    setVisibility("visible");
    expect(reportViewed).not.toHaveBeenCalled();
  });

  it("does not report a card that is not waiting", () => {
    render(<Card id="p1" waiting={false} />);
    fire(0.6);
    expect(reportViewed).not.toHaveBeenCalled();
  });

  it("reports an id once per page load", () => {
    const first = render(<Card id="p1" waiting />);
    fire(0.6);
    first.unmount();
    render(<Card id="p1" waiting />);
    fire(0.6);
    expect(reportViewed).toHaveBeenCalledTimes(1);
  });

  it("reports again after a rejected post", async () => {
    reportViewed.mockRejectedValueOnce(new Error("offline"));
    render(<Card id="p1" waiting />);
    fire(0.6);
    await act(async () => {});
    fire(0);
    fire(0.6);
    expect(reportViewed).toHaveBeenCalledTimes(2);
  });

  it("reports nothing without IntersectionObserver", () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    render(<Card id="p1" waiting />);
    expect(reportViewed).not.toHaveBeenCalled();
  });
});
