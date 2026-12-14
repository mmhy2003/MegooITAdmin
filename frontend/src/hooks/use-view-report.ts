"use client";

import { useCallback, useEffect, useRef } from "react";
import { reportViewed } from "@/lib/assistant/api";

/** The proposals reported as viewed on this page load. */
const reported = new Set<string>();

/** Forget every report, as a new page load would. For tests. */
export function resetViewReports(): void {
  reported.clear();
}

/**
 * Report a waiting proposal as viewed the first time its element is at least half on screen in a visible tab, once
 * per page load. A failed report is sent again the next time the element is shown. Pass the result as the element's
 * ref. Without IntersectionObserver nothing is reported.
 */
export function useViewReport(id: string, waiting: boolean): (element: Element | null) => void {
  const waitingRef = useRef(waiting);
  const detach = useRef<(() => void) | null>(null);

  useEffect(() => {
    waitingRef.current = waiting;
  }, [waiting]);

  useEffect(() => () => detach.current?.(), []);

  return useCallback(
    (element: Element | null) => {
      detach.current?.();
      detach.current = null;
      if (element === null || typeof IntersectionObserver === "undefined") return;

      // Whether the element is at least half on screen, whatever the tab's visibility.
      let shown = false;
      const report = () => {
        if (!shown || document.visibilityState !== "visible" || !waitingRef.current || reported.has(id)) return;
        reported.add(id);
        reportViewed(id).catch(() => reported.delete(id));
      };
      const observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) shown = entry.isIntersecting && entry.intersectionRatio >= 0.5;
          report();
        },
        { threshold: 0.5 },
      );
      observer.observe(element);
      document.addEventListener("visibilitychange", report);
      detach.current = () => {
        observer.disconnect();
        document.removeEventListener("visibilitychange", report);
      };
    },
    [id],
  );
}
