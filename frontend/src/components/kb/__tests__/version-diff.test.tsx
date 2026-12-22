import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { VersionDiff } from "@/components/kb/version-diff";

describe("VersionDiff", () => {
  it("marks kept, removed and added lines in monospace", () => {
    render(<VersionDiff before={"# Nginx\nreload\nok"} after={"# Nginx\nrestart\nok"} />);

    const diff = screen.getByTestId("version-diff");
    expect(diff).toHaveClass("font-mono");
    const lines = Array.from(diff.querySelectorAll("[data-kind]"));
    expect(lines.map((line) => [line.getAttribute("data-kind"), line.textContent])).toEqual([
      ["same", "  # Nginx"],
      ["del", "- reload"],
      ["add", "+ restart"],
      ["same", "  ok"],
    ]);
    expect(lines[1]).toHaveClass("text-pink-ink");
    expect(lines[2]).toHaveClass("text-green-ink");
  });
});
