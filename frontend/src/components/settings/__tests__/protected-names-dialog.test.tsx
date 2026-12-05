import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProtectedNamesDialog } from "@/components/settings/protected-names-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import { checkName } from "@/lib/processes/protected";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const GROUP = { id: "g1", name: "staging" };
const POSTGRES = { id: "n1", name: "postgres", created_at: "2026-11-01T00:00:00Z" };
const NGINX = { id: "n2", name: "nginx", created_at: "2026-11-01T00:00:00Z" };
const PATH = "/server-groups/g1/protected-processes";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi({ canManage = true, names = [POSTGRES, NGINX], add }: {
  canManage?: boolean;
  names?: (typeof POSTGRES)[];
  add?: () => unknown;
} = {}) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path === PATH && !init) return { can_manage: canManage, names };
    if (path === PATH && init?.method === "POST") return add ? add() : POSTGRES;
    if (path.startsWith(`${PATH}/`) && init?.method === "DELETE") return undefined;
    throw new Error(`unexpected ${path}`);
  });
}

function listCalls() {
  return vi.mocked(apiFetch).mock.calls.filter(([path, init]) => path === PATH && !init).length;
}

function renderDialog() {
  render(<ProtectedNamesDialog group={GROUP} open onOpenChange={vi.fn()} />);
  return userEvent.setup();
}

describe("checkName", () => {
  it("takes 1 to 15 characters without whitespace, control characters or /", () => {
    expect(checkName("postgres")).toBe(true);
    expect(checkName("a".repeat(15))).toBe(true);
    expect(checkName("kworker/0:1")).toBe(false);
    expect(checkName("a".repeat(16))).toBe(false);
    expect(checkName("a b")).toBe(false);
    expect(checkName("a\tb")).toBe(false);
    expect(checkName("a\u0007")).toBe(false);
    expect(checkName("")).toBe(false);
  });
});

describe("ProtectedNamesDialog", () => {
  it("lists the group's names and says a name matches the Name column exactly", async () => {
    mockApi();
    renderDialog();

    expect(screen.getByRole("heading", { name: "Protected names of staging" })).toBeInTheDocument();
    const list = within(await screen.findByRole("list", { name: "Protected names" }));
    expect(list.getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      expect.stringContaining("postgres"),
      expect.stringContaining("nginx"),
    ]);
    expect(
      screen.getByText(
        "A name matches the Name column exactly. Linux keeps 15 characters of a name, so postgres protects " +
          "PostgreSQL and postgresql protects nothing.",
      ),
    ).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith(PATH);
  });

  it("adds a name and reloads", async () => {
    mockApi();
    const user = renderDialog();

    const input = await screen.findByRole("textbox", { name: "Name" });
    await user.type(input, "redis-server");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(apiFetch).toHaveBeenCalledWith(PATH, { method: "POST", body: { name: "redis-server" } });
    await waitFor(() => expect(listCalls()).toBe(2));
    expect(input).toHaveValue("");
  });

  it("removes a name and reloads", async () => {
    mockApi();
    const user = renderDialog();

    await user.click(await screen.findByRole("button", { name: "Remove nginx" }));

    expect(apiFetch).toHaveBeenCalledWith(`${PATH}/n2`, { method: "DELETE" });
    await waitFor(() => expect(listCalls()).toBe(2));
  });

  it("refuses a name that breaks the rules without asking the server", async () => {
    mockApi();
    const user = renderDialog();

    await user.type(await screen.findByRole("textbox", { name: "Name" }), "a b");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(screen.getByText("A name is 1 to 15 characters, without spaces or /.")).toBeInTheDocument();
    expect(vi.mocked(apiFetch).mock.calls.filter(([, init]) => init)).toEqual([]);
  });

  it("says when the name is protected already", async () => {
    mockApi({
      add: () => {
        throw new ApiError(409, "name_exists");
      },
    });
    const user = renderDialog();

    const input = await screen.findByRole("textbox", { name: "Name" });
    await user.type(input, "postgres");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByText("This name is protected already.")).toBeInTheDocument();
    expect(input).toHaveValue("postgres");
  });

  it("says when the group has 50 names already", async () => {
    mockApi({
      add: () => {
        throw new ApiError(409, "too_many_names");
      },
    });
    const user = renderDialog();

    await user.type(await screen.findByRole("textbox", { name: "Name" }), "redis-server");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByText("A group keeps at most 50 protected names.")).toBeInTheDocument();
  });

  it("shows the names without the form or remove buttons to someone who cannot manage them", async () => {
    mockApi({ canManage: false });
    renderDialog();

    await screen.findByRole("list", { name: "Protected names" });
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
  });

  it("says when the group has no names yet", async () => {
    mockApi({ names: [] });
    renderDialog();

    expect(await screen.findByText("This group has no protected names yet.")).toBeInTheDocument();
  });
});
