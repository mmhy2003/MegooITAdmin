import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { GivenLine } from "@/components/assistant/given-line";
import type { GivenEntry } from "@/lib/assistant/api";

const PROFILE: GivenEntry = {
  entry_id: "e1",
  version: 3,
  type: "server_profile",
  title: "web-1",
  state: "platform",
  servers: ["web-1"],
};
const FIX: GivenEntry = {
  entry_id: "e2",
  version: 1,
  type: "resolution",
  title: "Logs filled the disk",
  state: "unreviewed",
  servers: ["web-1", "web-2"],
};
const CHECKED: GivenEntry = { ...FIX, entry_id: "e3", title: "Old kernels filled /boot", state: "verified" };

describe("GivenLine", () => {
  it.each([
    [[PROFILE, FIX, CHECKED], "Given before the start: 1 profile, 2 resolutions"],
    [[FIX, PROFILE, { ...PROFILE, entry_id: "e4" }], "Given before the start: 2 profiles, 1 resolution"],
    [[FIX], "Given before the start: 1 resolution"],
    [[PROFILE], "Given before the start: 1 profile"],
  ])("counts the entries of each type (%#)", (entries, line) => {
    render(<GivenLine entries={entries} />);
    expect(screen.getByRole("button", { name: line })).toBeInTheDocument();
  });

  it("is closed at first, and lists the entries once open", async () => {
    render(<GivenLine entries={[PROFILE, FIX]} />);
    const toggle = screen.getByRole("button");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument();

    await userEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const [profile, fix] = screen.getAllByRole("listitem");
    expect(within(profile).getByRole("link", { name: "web-1" })).toHaveAttribute("href", "/knowledge-base/e1");
    expect(profile).toHaveTextContent("Server profile");
    expect(profile).toHaveTextContent("version 3");
    expect(within(fix).getByRole("link", { name: "Logs filled the disk" })).toHaveAttribute(
      "href",
      "/knowledge-base/e2",
    );
    expect(fix).toHaveTextContent("Resolution");
    expect(fix).toHaveTextContent("version 1");
    expect(fix).toHaveTextContent("web-1, web-2");
  });

  it("says which entries no person has checked", async () => {
    render(<GivenLine entries={[PROFILE, FIX, CHECKED]} />);
    await userEvent.click(screen.getByRole("button"));
    const noted = screen.getAllByRole("listitem").map((item) => item.textContent?.includes("Not checked by a person"));
    expect(noted).toEqual([false, true, false]);
  });
});
