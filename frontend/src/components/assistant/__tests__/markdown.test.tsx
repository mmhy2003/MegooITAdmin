import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "@/components/assistant/markdown";

describe("Markdown", () => {
  it("draws a list, bold text, a code block and a table", () => {
    const text = [
      "- first",
      "- second",
      "",
      "Disk is **almost full**.",
      "",
      "```",
      "df -h /var",
      "```",
      "",
      "| Mount | Use |",
      "| --- | --- |",
      "| /var | 91% |",
    ].join("\n");
    const { container } = render(<Markdown text={text} />);
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["first", "second"]);
    expect(container.querySelector("strong")).toHaveTextContent("almost full");
    expect(container.querySelector("pre code")).toHaveTextContent("df -h /var");
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "91%" })).toBeInTheDocument();
  });

  it("draws no image", () => {
    const { container } = render(<Markdown text="See ![x](http://a/b.png) here" />);
    expect(container.querySelector("img")).toBeNull();
  });

  it("shows HTML as text and adds no script", () => {
    const { container } = render(<Markdown text="<script>alert(1)</script>" />);
    expect(container.querySelector("script")).toBeNull();
    expect(container).toHaveTextContent("<script>alert(1)</script>");
  });

  // mailto: passes react-markdown's own URL filter: only http and https may be links here.
  it.each(["javascript:alert(1)", "ftp://x", "mailto:a@x.example"])("draws no link to %s, keeps its text", (url) => {
    const { container } = render(<Markdown text={`Open [a](${url}) now`} />);
    expect(container.querySelector("a")).toBeNull();
    expect(container).toHaveTextContent("Open a now");
  });

  it("opens an https link in a new tab without a referrer", () => {
    render(<Markdown text="[a](https://x.example)" />);
    const link = screen.getByRole("link", { name: "a" });
    expect(link).toHaveAttribute("href", "https://x.example");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer noopener");
  });
});
