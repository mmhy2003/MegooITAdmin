import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Excerpt } from "@/components/kb/excerpt";

describe("Excerpt", () => {
  it("marks each piece that matches, and only those", () => {
    const { container } = render(
      <Excerpt
        pieces={[
          { text: "…the ", match: false },
          { text: "disk", match: true },
          { text: " was full, so the ", match: false },
          { text: "Disk", match: true },
          { text: " grew…", match: false },
        ]}
      />,
    );
    expect([...container.querySelectorAll("mark")].map((m) => m.textContent)).toEqual(["disk", "Disk"]);
    expect(container).toHaveTextContent("…the disk was full, so the Disk grew…");
  });

  it("shows markup in a text as text", () => {
    const { container } = render(
      <Excerpt
        pieces={[
          { text: "<b>bold</b> ", match: false },
          { text: "<img src=x>", match: true },
        ]}
      />,
    );
    expect(container).toHaveTextContent("<b>bold</b> <img src=x>");
    expect(container.querySelector("b, img")).toBeNull();
  });
});
