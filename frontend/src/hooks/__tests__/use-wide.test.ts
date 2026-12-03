import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { mockMatchMedia } from "@/__tests__/helpers/match-media";
import { useIsWide } from "@/hooks/use-wide";

describe("useIsWide", () => {
  it("is true on a wide window", () => {
    mockMatchMedia({ width: 1280 });
    expect(renderHook(() => useIsWide()).result.current).toBe(true);
  });

  it("is false on a narrow window", () => {
    mockMatchMedia({ width: 800 });
    expect(renderHook(() => useIsWide()).result.current).toBe(false);
  });
});
