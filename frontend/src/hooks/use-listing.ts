"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "@/lib/api";

export const LISTING_EVERY_MS = 5_000;

/**
 * Reads at once while `active` and the tab is visible, then again `everyMs` after each answer, so a slow server is
 * never asked faster than it answers. A hidden tab reads nothing and reads at once when it is visible again. `again()`
 * reads now. A failed read keeps the last answer and sets `failed` (ApiError's detail, else "error"); a late answer of
 * an older read is dropped.
 */
export function useListing<T>(
  read: () => Promise<T>,
  active: boolean,
  everyMs: number = LISTING_EVERY_MS,
): { answer: T | null; failed: string | null; again: () => void } {
  const [answer, setAnswer] = useState<T | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const latest = useRef(read);
  // Reads now while the effect runs; null while inactive or unmounted.
  const readNow = useRef<(() => void) | null>(null);

  useEffect(() => {
    latest.current = read;
  }, [read]);

  useEffect(() => {
    if (!active) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Each read takes the next number; only the newest read's answer is kept.
    let newest = 0;
    let stopped = false;

    const later = () => {
      clearTimeout(timer);
      if (!stopped && document.visibilityState === "visible") timer = setTimeout(run, everyMs);
    };
    function run() {
      clearTimeout(timer);
      timer = undefined;
      if (stopped || document.visibilityState !== "visible") return;
      const mine = ++newest;
      latest.current().then(
        (value) => {
          if (stopped || mine !== newest) return;
          setAnswer(value);
          setFailed(null);
          later();
        },
        (error: unknown) => {
          if (stopped || mine !== newest) return;
          setFailed(error instanceof ApiError ? error.detail : "error");
          later();
        },
      );
    }
    function changed() {
      clearTimeout(timer);
      timer = undefined;
      if (document.visibilityState === "visible") run();
    }

    readNow.current = run;
    run();
    document.addEventListener("visibilitychange", changed);
    return () => {
      stopped = true;
      clearTimeout(timer);
      readNow.current = null;
      document.removeEventListener("visibilitychange", changed);
    };
  }, [active, everyMs]);

  const again = useCallback(() => readNow.current?.(), []);
  return { answer, failed, again };
}
