import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EvidenceBlock } from "@/components/assistant/evidence-block";
import type { EvidenceStored } from "@/lib/assistant/api";

function piece(extra: Partial<EvidenceStored> = {}): EvidenceStored {
  return {
    kind: "terminal", server_id: "s1", server: "web-1", label: "Terminal selection", text: "a\nb\nc", lines: 3,
    redacted: 0, masked: 0, ...extra,
  };
}

describe("EvidenceBlock", () => {
  it("shows the label, the server and the line count", () => {
    render(<EvidenceBlock evidence={piece()} />);
    expect(screen.getByText("Terminal selection")).toBeInTheDocument();
    expect(screen.getByText("web-1")).toBeInTheDocument();
    expect(screen.getByText("3 lines")).toBeInTheDocument();
  });

  it("shows no counts of redacted or masked text when there is none", () => {
    render(<EvidenceBlock evidence={piece()} />);
    expect(screen.queryByText(/redacted/)).toBeNull();
    expect(screen.queryByText(/masked/)).toBeNull();
  });

  it("shows how many values were redacted and masked", () => {
    render(<EvidenceBlock evidence={piece({ text: "x [REDACTED:DB] [SECRET-LIKE]", redacted: 2, masked: 1 })} />);
    expect(screen.getByText("2 redacted")).toBeInTheDocument();
    expect(screen.getByText("1 masked")).toBeInTheDocument();
  });

  it("shows a short text whole", () => {
    render(<EvidenceBlock evidence={piece()} />);
    expect(screen.getByTestId("evidence-text").textContent).toBe("a\nb\nc");
    expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
  });

  it("collapses a text longer than 6 lines behind Show all", async () => {
    const text = Array.from({ length: 9 }, (_, i) => `line ${i + 1}`).join("\n");
    render(<EvidenceBlock evidence={piece({ text, lines: 9 })} />);
    expect(screen.getByTestId("evidence-text").textContent).toBe(text.split("\n").slice(0, 6).join("\n"));
    await userEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(screen.getByTestId("evidence-text").textContent).toBe(text);
    expect(screen.getByRole("button", { name: "Show less" })).toBeInTheDocument();
  });
});
