import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FactsCard } from "@/components/kb/facts-card";
import { formatTime } from "@/components/profile/profile-page";
import type { KbFacts } from "@/lib/kb/api";

const WARNING = "These facts are more than 3 days old. The server may not be reachable.";

function facts(over: Partial<KbFacts> = {}): KbFacts {
  return {
    lines: [
      { label: "OS", value: "Debian GNU/Linux 12 (bookworm)" },
      { label: "CPUs", value: "4" },
    ],
    at: "2026-11-05T10:00:00Z",
    refreshed_at: "2026-11-06T10:00:00Z",
    out_of_date: false,
    ...over,
  };
}

describe("FactsCard", () => {
  it("shows each line and when the server told it", () => {
    render(<FactsCard facts={facts()} />);

    expect(screen.getByRole("heading", { name: "Facts" })).toBeInTheDocument();
    expect(screen.getByText("OS", { selector: "dt" }).nextElementSibling).toHaveTextContent(
      "Debian GNU/Linux 12 (bookworm)",
    );
    expect(screen.getByText("CPUs", { selector: "dt" }).nextElementSibling).toHaveTextContent("4");
    expect(
      screen.getByText(`As of ${formatTime("2026-11-05T10:00:00Z")}. The platform refreshes them by itself.`),
    ).toBeInTheDocument();
  });

  it("warns only when the facts are out of date", () => {
    const { rerender } = render(<FactsCard facts={facts()} />);
    expect(screen.queryByText(WARNING)).toBeNull();

    rerender(<FactsCard facts={facts({ out_of_date: true })} />);
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it("shows a value as it is, neither HTML nor Markdown", () => {
    const lines = [
      { label: "Containers", value: "<b>x</b>" },
      { label: "Services", value: "**y** [z](https://example.com)" },
    ];
    render(<FactsCard facts={facts({ lines })} />);

    expect(screen.getByText("<b>x</b>")).toBeInTheDocument();
    expect(screen.getByText("**y** [z](https://example.com)")).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
