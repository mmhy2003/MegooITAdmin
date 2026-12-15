import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ActorBadge } from "@/components/audit/actor-badge";

describe("ActorBadge", () => {
  it("shows a human in cyan", () => {
    render(<ActorBadge type="human" />);
    expect(screen.getByText("Human")).toHaveClass("uppercase", "text-cyan-ink", "border-cyan");
  });

  it("shows an AI agent in violet", () => {
    render(<ActorBadge type="agent" />);
    expect(screen.getByText("AI agent")).toHaveClass("uppercase", "text-violet", "border-violet");
  });

  it("shows the system muted", () => {
    render(<ActorBadge type="system" />);
    expect(screen.getByText("System")).toHaveClass("uppercase", "text-muted-foreground");
  });
});
