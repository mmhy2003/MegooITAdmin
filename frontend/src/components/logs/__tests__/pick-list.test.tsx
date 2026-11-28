import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { MAX_ROWS, PickList, type PickRow } from "@/components/logs/pick-list";

const ROWS: PickRow[] = [
  { value: "nginx.service", detail: "A high performance web server" },
  { value: "ssh.service", detail: "OpenBSD Secure Shell server" },
  { value: "cron.service", detail: "Regular background program processing daemon", disabled: true, note: "In the view" },
];

/** Holds the field's value, so typing and picking update it as the pickers do. */
function Harness({ rows, status = null, onChange = () => {} }: {
  rows: PickRow[] | null;
  status?: ReactNode;
  onChange?: (value: string) => void;
}) {
  const [value, setValue] = useState("");
  return (
    <PickList id="unit" label="Unit" placeholder="nginx.service" value={value} invalid={false} rows={rows}
      status={status} onChange={(next) => {
        onChange(next);
        setValue(next);
      }} />
  );
}

function renderList(rows: PickRow[] | null = ROWS, status: ReactNode = null) {
  const onChange = vi.fn();
  render(<Harness rows={rows} status={status} onChange={onChange} />);
  return { onChange, user: userEvent.setup(), field: screen.getByRole("combobox", { name: "Unit" }) };
}

describe("PickList", () => {
  it("ties the field to a list of the rows", () => {
    const { field } = renderList();

    const list = screen.getByRole("listbox", { name: "Unit" });
    expect(field).toHaveAttribute("aria-controls", list.id);
    expect(field).toHaveAttribute("aria-expanded", "true");
    const options = within(list).getAllByRole("option");
    expect(options).toHaveLength(3);
    expect(options[1]).toHaveTextContent("ssh.service");
    expect(options[1]).toHaveTextContent("OpenBSD Secure Shell server");
  });

  it("picks a row that is clicked and marks it", async () => {
    const { user, field, onChange } = renderList();

    await user.click(screen.getByRole("option", { name: /ssh\.service/ }));

    expect(onChange).toHaveBeenCalledWith("ssh.service");
    expect(field).toHaveValue("ssh.service");
    expect(screen.getByRole("option", { name: /ssh\.service/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("option", { name: /nginx\.service/ })).toHaveAttribute("aria-selected", "false");
  });

  it("moves with the arrow keys and picks with Enter", async () => {
    const { user, field, onChange } = renderList();
    const options = screen.getAllByRole("option");

    await user.click(field);
    await user.keyboard("{ArrowDown}");
    expect(field).toHaveAttribute("aria-activedescendant", options[0].id);
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowUp}");
    expect(field).toHaveAttribute("aria-activedescendant", options[1].id);
    await user.keyboard("{ArrowUp}{ArrowUp}");
    expect(field).toHaveAttribute("aria-activedescendant", options[0].id);
    await user.keyboard("{ArrowDown}{Enter}");

    expect(onChange).toHaveBeenCalledWith("ssh.service");
    expect(field).toHaveValue("ssh.service");
  });

  it("does not pick a disabled row, and shows its note", async () => {
    const { user, field, onChange } = renderList();
    const cron = screen.getByRole("option", { name: /cron\.service/ });

    expect(cron).toHaveAttribute("aria-disabled", "true");
    expect(cron).toHaveTextContent("In the view");
    await user.click(cron);
    await user.click(field);
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}");
    expect(field).toHaveAttribute("aria-activedescendant", cron.id);
    await user.keyboard("{Enter}");

    expect(onChange).not.toHaveBeenCalled();
    expect(field).toHaveValue("");
  });

  it("marks the part of the value and of the detail that matches the field", async () => {
    const onChange = vi.fn();
    function Typed() {
      const [value, setValue] = useState("ssh");
      return (
        <PickList id="unit" label="Unit" placeholder="" value={value} invalid={false} status={null}
          rows={[{ value: "ssh.service", detail: "OpenSSH server" }]} onChange={(next) => {
            onChange(next);
            setValue(next);
          }} />
      );
    }
    render(<Typed />);

    const option = screen.getByRole("option");
    const marks = option.querySelectorAll("mark");
    expect([...marks].map((m) => m.textContent)).toEqual(["ssh", "SSH"]);
    expect(option).toHaveTextContent("ssh.service");
  });

  it("draws at most MAX_ROWS rows and says how many match", () => {
    const many = Array.from({ length: 250 }, (_, i) => ({ value: `unit-${i}.service` }));
    renderList(many);

    expect(MAX_ROWS).toBe(200);
    expect(screen.getAllByRole("option")).toHaveLength(200);
    expect(screen.getByText("Showing 200 of 250 matches. Type more to narrow them.")).toBeInTheDocument();
  });

  it("shows the field alone while there is no list, and typing still calls onChange", async () => {
    const { user, field, onChange } = renderList(null, <span>Reading the services…</span>);

    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(field).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("Reading the services…")).toBeInTheDocument();
    await user.type(field, "x.service");

    expect(onChange).toHaveBeenLastCalledWith("x.service");
    expect(field).toHaveValue("x.service");
  });

  it("puts the status line under the list", () => {
    renderList(ROWS, <span>3 services</span>);

    const list = screen.getByRole("listbox");
    const status = screen.getByText("3 services");
    expect(list.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
