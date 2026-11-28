"use client";

import { CheckIcon } from "lucide-react";
import { useEffect, useState, type KeyboardEvent, type ReactNode } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** The rows drawn at most: past them the list says how many match, so a person types more. */
export const MAX_ROWS = 200;

export type PickRow = { value: string; detail?: string; badge?: ReactNode; disabled?: boolean; note?: string };

/**
 * A field with the list of what it may hold under it, as a combobox: a click or Enter on a row puts the row's value in
 * the field. The field stays free text, so a name that is not listed can still be typed.
 */
export function PickList({ id, label, placeholder, value, onChange, invalid, rows, status }: {
  id: string;
  label: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  invalid: boolean;
  /** Already narrowed; null while there is no list (reading or failed): the field alone. */
  rows: PickRow[] | null;
  /** The line under the list: the count, the reading, the failure. */
  status: ReactNode;
}) {
  // The active row belongs to the value it was chosen under: typing or picking resets it.
  const [active, setActive] = useState<{ value: string; index: number } | null>(null);
  const shown = rows?.slice(0, MAX_ROWS) ?? [];
  const index = active !== null && active.value === value && active.index < shown.length ? active.index : -1;
  const rowId = (i: number) => `${id}-row-${i}`;

  useEffect(() => {
    if (index < 0) return;
    const el = document.getElementById(`${id}-row-${index}`);
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
  }, [id, index]);

  function pick(row: PickRow) {
    if (!row.disabled) onChange(row.value);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (shown.length === 0) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = e.key === "ArrowDown" ? Math.min(index + 1, shown.length - 1) : Math.max(index - 1, 0);
      setActive({ value, index: next });
    } else if (e.key === "Enter" && index >= 0 && !shown[index].disabled) {
      e.preventDefault();
      pick(shown[index]);
    }
  }

  return (
    <div className="grid gap-2">
      <Label id={`${id}-label`} htmlFor={id}>{label}</Label>
      <Input id={id} role="combobox" aria-autocomplete="list" aria-expanded={shown.length > 0}
        aria-controls={`${id}-list`} aria-activedescendant={index >= 0 ? rowId(index) : undefined} maxLength={255}
        placeholder={placeholder} className="font-mono" value={value} aria-invalid={invalid ? true : undefined}
        onChange={(e) => onChange(e.target.value)} onKeyDown={onKeyDown} />
      {rows !== null && rows.length > 0 && (
        <ul id={`${id}-list`} role="listbox" aria-labelledby={`${id}-label`}
          className="max-h-56 overflow-y-auto rounded-md border text-sm">
          {shown.map((row, i) => (
            <li key={row.value} id={rowId(i)} role="option" aria-selected={row.value === value}
              aria-disabled={row.disabled ? true : undefined} onMouseDown={(e) => e.preventDefault()}
              onClick={() => pick(row)}
              className={`flex items-center gap-2 px-2 py-1 ${i === index ? "bg-accent" : ""} ${row.disabled
                ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:bg-accent"}`}>
              <CheckIcon aria-hidden className={`size-4 shrink-0 ${row.value === value ? "" : "invisible"}`} />
              <span className="min-w-0 flex-1">
                <span className="block font-mono break-all"><Highlight text={row.value} query={value} /></span>
                {row.detail && (
                  <span className="block text-muted-foreground"><Highlight text={row.detail} query={value} /></span>
                )}
              </span>
              {row.badge}
              {row.note && <span className="shrink-0 text-xs text-muted-foreground">{row.note}</span>}
            </li>
          ))}
        </ul>
      )}
      {rows !== null && rows.length > MAX_ROWS && (
        <p className="text-sm text-muted-foreground">
          Showing {MAX_ROWS} of {rows.length} matches. Type more to narrow them.
        </p>
      )}
      {status}
    </div>
  );
}

/** The text with its first case-insensitive occurrence of `query` in a mark. */
function Highlight({ text, query }: { text: string; query: string }) {
  const at = query === "" ? -1 : text.toLowerCase().indexOf(query.toLowerCase());
  if (at < 0) return text;
  return (
    <>
      {text.slice(0, at)}
      <mark className="rounded-xs bg-primary/20 text-inherit">{text.slice(at, at + query.length)}</mark>
      {text.slice(at + query.length)}
    </>
  );
}
