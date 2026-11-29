"use client";

import { XIcon } from "lucide-react";
import { useState, type KeyboardEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { addTag, MAX_TAGS } from "@/lib/servers";

type ChipProps = {
  id: string;
  value: string[];
  onChange: (values: string[]) => void;
  /** The values with the typed one added; the same array to ignore it, or a message saying why it is refused. */
  add: (values: string[], text: string) => string[] | string;
  /** Disables the input once there are this many; without it, `add` says when the list is full. */
  max?: number;
  placeholder: string;
  /** What one value is, for its remove button: "tag", "account". */
  noun: string;
  /** Values offered while typing. */
  suggestions?: string[];
  /** The id of a help text under the input. */
  describedBy?: string;
};

/** The values as chips, and an input that adds one on Enter or a comma; Enter never submits the form. */
export function ChipInput({ id, value, onChange, add, max, placeholder, noun, suggestions, describedBy }: ChipProps) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const listId = suggestions ? `${id}-suggestions` : undefined;
  const errorId = `${id}-error`;
  const describers = [describedBy, error === null ? undefined : errorId].filter(Boolean).join(" ");

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter" && event.key !== ",") return;
    event.preventDefault();
    const next = add(value, text);
    if (typeof next === "string") {
      setError(next);
    } else if (next !== value) {
      onChange(next);
      setText("");
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {value.map((item) => (
            <Badge key={item} variant="secondary" className="pr-0.5">
              {item}
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="size-4 rounded-full"
                aria-label={`Remove ${noun} ${item}`}
                onClick={() => onChange(value.filter((v) => v !== item))}
              >
                <XIcon />
              </Button>
            </Badge>
          ))}
        </div>
      )}
      <Input
        id={id}
        placeholder={placeholder}
        list={listId}
        value={text}
        aria-invalid={error !== null || undefined}
        aria-describedby={describers || undefined}
        onChange={(event) => {
          setText(event.target.value);
          setError(null);
        }}
        onKeyDown={onKeyDown}
        disabled={max !== undefined && value.length >= max}
      />
      {error !== null && (
        <p id={errorId} className="text-sm text-destructive">
          {error}
        </p>
      )}
      {suggestions && (
        <datalist id={listId}>
          {suggestions
            .filter((s) => !value.includes(s))
            .map((s) => (
              <option key={s} value={s} />
            ))}
        </datalist>
      )}
    </div>
  );
}

type Props = {
  id: string;
  value: string[];
  onChange: (tags: string[]) => void;
  /** The tags already in use, offered while typing. */
  suggestions: string[];
};

/** The chosen tags as chips; an invalid tag, a duplicate or one too many is ignored. */
export function TagInput({ id, value, onChange, suggestions }: Props) {
  return (
    <ChipInput
      id={id}
      value={value}
      onChange={onChange}
      add={addTag}
      max={MAX_TAGS}
      placeholder="Type a tag, then Enter"
      noun="tag"
      suggestions={suggestions}
    />
  );
}
