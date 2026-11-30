import type { RecordingEvent } from "@/lib/recording/format";

/** Typed input as readable text: Enter as ⏎, control keys as ^C, and arrows, Tab, Backspace and Escape as signs. */

export type TypedLine = { t: number; text: string };

const ENTER = "⏎";
const ESC = "\x1b";
const SIGNS: Record<string, string> = { "\r": ENTER, "\n": ENTER, "\t": "⇥", "\x7f": "⌫", "\b": "⌫" };
const ARROWS: Record<string, string> = { A: "↑", B: "↓", C: "→", D: "←" };
/** A CSI or SS3 key sequence after ESC: `[` or `O`, parameters, then one final byte. */
const SEQUENCE = /^([[O])([0-?]*[ -/]*)([@-~])/;

/** `text` with each key in a readable form. */
function keysOf(text: string): string {
  let out = "";
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (char === ESC) {
      const match = SEQUENCE.exec(text.slice(i + 1));
      if (match === null) {
        out += "⎋";
        continue;
      }
      const [whole, , params, final] = match;
      out += params === "" && Object.hasOwn(ARROWS, final) ? ARROWS[final] : "⎋" + whole;
      i += whole.length;
    } else if (Object.hasOwn(SIGNS, char)) {
      out += SIGNS[char];
    } else if (char < " ") {
      out += "^" + String.fromCharCode(char.charCodeAt(0) + 64);
    } else {
      out += char;
    }
  }
  return out;
}

/** The keys in one piece of typed input. */
export function typedText(bytes: Uint8Array): string {
  return keysOf(new TextDecoder().decode(bytes));
}

/** The typed input of a recording, one line per Enter, each at the time of its first key. */
export function typedLines(events: RecordingEvent[]): TypedLine[] {
  const decoder = new TextDecoder();
  const lines: TypedLine[] = [];
  let line: TypedLine | null = null;
  for (const event of events) {
    if (event.kind !== "input") continue;
    for (const key of keysOf(decoder.decode(event.data, { stream: true }))) {
      line ??= { t: event.t, text: "" };
      line.text += key;
      if (key === ENTER) {
        lines.push(line);
        line = null;
      }
    }
  }
  if (line !== null) lines.push(line);
  return lines;
}
