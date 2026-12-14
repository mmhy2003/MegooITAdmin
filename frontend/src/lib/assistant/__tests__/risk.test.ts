import { describe, expect, it } from "vitest";
import { riskOf } from "@/lib/assistant/risk";

describe("riskOf", () => {
  it("colours a server read cyan", () => {
    expect(riskOf("server_read")).toEqual({
      label: "Server read",
      text: "text-cyan-ink",
      border: "border-cyan",
      bg: "bg-cyan/10",
    });
  });

  it("colours a change amber", () => {
    expect(riskOf("change")).toEqual({
      label: "Change",
      text: "text-amber-ink",
      border: "border-amber",
      bg: "bg-amber/10",
    });
  });

  it("colours destructive and forbidden pink", () => {
    expect(riskOf("destructive")).toEqual({
      label: "Destructive",
      text: "text-pink-ink",
      border: "border-pink",
      bg: "bg-pink/10",
    });
    expect(riskOf("forbidden")).toEqual({
      label: "Forbidden",
      text: "text-pink-ink",
      border: "border-pink",
      bg: "bg-pink/10",
    });
  });

  it("colours a platform read muted, by its name", () => {
    expect(riskOf("platform_read")).toEqual({
      label: "Platform read",
      text: "text-muted-foreground",
      border: "border-line",
      bg: "bg-muted",
    });
  });

  it("falls back to muted for a class it does not know", () => {
    expect(riskOf("cosmic")).toEqual({
      label: "cosmic",
      text: "text-muted-foreground",
      border: "border-line",
      bg: "bg-muted",
    });
  });
});
