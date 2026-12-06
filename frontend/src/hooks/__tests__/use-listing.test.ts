import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LISTING_EVERY_MS, useListing } from "@/hooks/use-listing";
import { ApiError } from "@/lib/api";

vi.mock("@/lib/auth/navigate");

let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

function show(state: DocumentVisibilityState) {
  visibility = state;
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** A read whose answers the test gives one by one, in any order. */
function controlled<T>() {
  const pending: { resolve: (value: T) => void; reject: (error: unknown) => void }[] = [];
  const read = vi.fn(
    () =>
      new Promise<T>((resolve, reject) => {
        pending.push({ resolve, reject });
      }),
  );
  return { read, pending };
}

async function settle(fn: () => void) {
  await act(async () => {
    fn();
    await Promise.resolve();
  });
}

describe("useListing", () => {
  beforeEach(() => {
    visibility = "visible";
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("reads at once when active, then 5 seconds after each answer", async () => {
    expect(LISTING_EVERY_MS).toBe(5_000);
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    expect(read).toHaveBeenCalledTimes(1);
    await settle(() => pending[0].resolve(1));
    expect(result.current).toMatchObject({ answer: 1, failed: null });
    await advance(4_999);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("waits for a slow answer before counting the 5 seconds", async () => {
    const { read, pending } = controlled<number>();
    renderHook(() => useListing(read, true));
    await advance(3_000);
    await settle(() => pending[0].resolve(1));
    await advance(4_999);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("reads at the given interval", async () => {
    const { read, pending } = controlled<number>();
    renderHook(() => useListing(read, true, 10_000));
    await settle(() => pending[0].resolve(1));
    await advance(9_999);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("reads nothing while the tab is hidden, and at once when it is visible again", async () => {
    visibility = "hidden";
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    await advance(60_000);
    expect(read).not.toHaveBeenCalled();
    show("visible");
    expect(read).toHaveBeenCalledTimes(1);
    await settle(() => pending[0].resolve(7));
    expect(result.current.answer).toBe(7);
  });

  it("stops reading when the tab is hidden", async () => {
    const { read, pending } = controlled<number>();
    renderHook(() => useListing(read, true));
    await settle(() => pending[0].resolve(1));
    show("hidden");
    await advance(60_000);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("reads now on again(), and waits 5 seconds after its answer", async () => {
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    await settle(() => pending[0].resolve(1));
    await advance(2_000);
    act(() => result.current.again());
    expect(read).toHaveBeenCalledTimes(2);
    await settle(() => pending[1].resolve(2));
    expect(result.current.answer).toBe(2);
    await advance(4_999);
    expect(read).toHaveBeenCalledTimes(2);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(3);
  });

  it("reads nothing while inactive", async () => {
    const { read } = controlled<number>();
    const { result, rerender } = renderHook(({ active }) => useListing(read, active), {
      initialProps: { active: false },
    });
    await advance(60_000);
    show("visible");
    act(() => result.current.again());
    expect(read).not.toHaveBeenCalled();
    rerender({ active: true });
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("keeps the last answer when a read fails and says why", async () => {
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    await settle(() => pending[0].resolve(1));
    await advance(5_000);
    await settle(() => pending[1].reject(new ApiError(403, "forbidden")));
    expect(result.current).toMatchObject({ answer: 1, failed: "forbidden" });
    await advance(5_000);
    await settle(() => pending[2].resolve(2));
    expect(result.current).toMatchObject({ answer: 2, failed: null });
  });

  it("says error for a failure that is not an ApiError", async () => {
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    await settle(() => pending[0].reject(new Error("boom")));
    expect(result.current).toMatchObject({ answer: null, failed: "error" });
  });

  it("never lets an older read's late answer replace a newer one", async () => {
    const { read, pending } = controlled<number>();
    const { result } = renderHook(() => useListing(read, true));
    act(() => result.current.again());
    expect(read).toHaveBeenCalledTimes(2);
    await settle(() => pending[1].resolve(2));
    await settle(() => pending[0].resolve(1));
    expect(result.current.answer).toBe(2);
    await settle(() => pending[0].reject(new ApiError(500, "late")));
    expect(result.current.failed).toBeNull();
  });

  it("reads nothing more once unmounted", async () => {
    const { read, pending } = controlled<number>();
    const { unmount } = renderHook(() => useListing(read, true));
    unmount();
    await settle(() => pending[0].resolve(1));
    await advance(60_000);
    expect(read).toHaveBeenCalledTimes(1);
  });
});
