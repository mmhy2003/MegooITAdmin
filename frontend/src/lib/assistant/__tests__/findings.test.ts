import { describe, expect, it } from "vitest";
import type { Finding, FindingKind } from "@/lib/assistant/api";
import {
  FINDING_LABELS,
  guessType,
  maskedPreview,
  reference,
  removeFinding,
  replaceFinding,
  valueOf,
} from "@/lib/assistant/findings";

// "pw=hunter22 and token ghp_abcdef here"
const TEXT = "pw=hunter22 and token ghp_abcdef here";
const FIRST: Finding = { kind: "assignment", start: 3, end: 11 };
const SECOND: Finding = { kind: "token", start: 22, end: 32 };

describe("replaceFinding", () => {
  it("keeps a later finding in place after a longer replacement and drops the replaced one", () => {
    const out = replaceFinding(TEXT, [FIRST, SECOND], 0, "${db-password-long}");
    expect(out.text).toBe("pw=${db-password-long} and token ghp_abcdef here");
    expect(out.findings).toHaveLength(1);
    expect(valueOf(out.text, out.findings[0])).toBe("ghp_abcdef");
  });

  it("keeps a later finding in place after a shorter replacement", () => {
    const out = replaceFinding(TEXT, [FIRST, SECOND], 0, "${x}");
    expect(out.text).toBe("pw=${x} and token ghp_abcdef here");
    expect(valueOf(out.text, out.findings[0])).toBe("ghp_abcdef");
    expect(out.findings[0].kind).toBe("token");
  });

  it("leaves an earlier finding alone", () => {
    const out = replaceFinding(TEXT, [FIRST, SECOND], 1, "${gh}");
    expect(out.text).toBe("pw=hunter22 and token ${gh} here");
    expect(out.findings).toEqual([FIRST]);
  });
});

describe("removeFinding", () => {
  it("cuts the finding out of the text", () => {
    const out = removeFinding(TEXT, [FIRST, SECOND], 0);
    expect(out.text).toBe("pw= and token ghp_abcdef here");
    expect(valueOf(out.text, out.findings[0])).toBe("ghp_abcdef");
  });
});

describe("maskedPreview", () => {
  it("shows at most 4 leading characters, then dots and the length", () => {
    const text = "x".repeat(5) + "abcdefghijklmnopqrstuvwxyz";
    expect(maskedPreview(text, { kind: "token", start: 5, end: 31 })).toBe("abcd•••••••• (26 characters)");
  });

  it("shows fewer characters of a short value", () => {
    expect(maskedPreview("secret", { kind: "assignment", start: 0, end: 6 })).toBe("s•••••••• (6 characters)");
    expect(maskedPreview("abc", { kind: "assignment", start: 0, end: 3 })).toBe("•••••••• (3 characters)");
  });
});

describe("guessType", () => {
  it("guesses a secret type from the finding's kind", () => {
    expect(guessType("private_key")).toBe("ssh_key");
    expect(guessType("token")).toBe("api_token");
    expect(guessType("auth_header")).toBe("api_token");
    expect(guessType("assignment")).toBe("password");
    expect(guessType("url_password")).toBe("password");
  });
});

describe("reference", () => {
  it("writes a vault reference", () => {
    expect(reference("db-password")).toBe("${db-password}");
  });
});

describe("FINDING_LABELS", () => {
  it("labels every kind of finding", () => {
    const kinds: FindingKind[] = ["private_key", "token", "assignment", "url_password", "auth_header"];
    expect(Object.keys(FINDING_LABELS).sort()).toEqual([...kinds].sort());
    expect(FINDING_LABELS.url_password).toBe("Password in a URL");
  });
});
