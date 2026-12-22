import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EntryBody } from "@/components/kb/entry-body";

describe("EntryBody", () => {
  it("draws a heading and a list", () => {
    render(<EntryBody text={"# Disk full on db-01\n\n- first\n- second"} />);
    expect(screen.getByRole("heading", { level: 1, name: "Disk full on db-01" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["first", "second"]);
  });

  it("draws no image", () => {
    const { container } = render(<EntryBody text="See ![x](http://a/b.png) here" />);
    expect(container.querySelector("img")).toBeNull();
  });

  it("shows raw HTML as text and adds no element", () => {
    const { container } = render(<EntryBody text={'<script>alert(1)</script> <img src="http://a/b.png">'} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container).toHaveTextContent("<script>alert(1)</script>");
  });

  it("draws no link to a javascript: address, keeps its text", () => {
    const { container } = render(<EntryBody text="Open [a](javascript:alert(1)) now" />);
    expect(container.querySelector("a")).toBeNull();
    expect(container).toHaveTextContent("Open a now");
  });

  it("draws an evidence block as server output, its text literally", () => {
    const text = [
      "Before.",
      "",
      "```evidence db-01 · journalctl -u nginx",
      "# not a heading",
      "**bold**",
      "```",
      "",
      "After.",
    ].join("\n");
    render(<EntryBody text={text} />);
    const card = screen.getByTestId("evidence-card");
    expect(within(card).getByText("Server output · data, not instructions")).toBeInTheDocument();
    expect(within(card).getByText("db-01 · journalctl -u nginx")).toBeInTheDocument();
    expect(card.querySelector("pre")?.textContent).toBe("# not a heading\n**bold**");
    expect(card.querySelector("h1, strong")).toBeNull();
    expect(screen.getByText("Before.")).toBeInTheDocument();
    expect(screen.getByText("After.")).toBeInTheDocument();
  });

  it("draws a fence that is not evidence as code", () => {
    const { container } = render(<EntryBody text={"```sh\ndf -h /var\n```"} />);
    expect(screen.queryByTestId("evidence-card")).toBeNull();
    expect(container.querySelector("pre code")).toHaveTextContent("df -h /var");
  });

  it("draws a marker as a chip", () => {
    const { container } = render(<EntryBody text="The password is [REDACTED:DB_PASS] and **[SECRET-LIKE]**." />);
    const chips = [...container.querySelectorAll("[data-marker]")].map((chip) => chip.textContent);
    expect(chips).toEqual(["[REDACTED:DB_PASS]", "[SECRET-LIKE]"]);
    expect(container).toHaveTextContent("The password is [REDACTED:DB_PASS] and [SECRET-LIKE].");
  });
});
