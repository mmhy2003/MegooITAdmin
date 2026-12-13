import type { Finding, FindingKind } from "@/lib/assistant/api";
import type { SecretType } from "@/lib/secrets";

/** Secret-like text the secret scan found in a message, and how to take it out before sending. */

export const FINDING_LABELS: Record<FindingKind, string> = {
  private_key: "Private key",
  token: "Token",
  assignment: "Password or key assignment",
  url_password: "Password in a URL",
  auth_header: "Authorization header",
};

/** The secret type a new vault secret most likely has for a finding of this kind. */
export function guessType(kind: FindingKind): SecretType {
  if (kind === "private_key") return "ssh_key";
  if (kind === "token" || kind === "auth_header") return "api_token";
  return "password";
}

export function valueOf(text: string, f: Finding): string {
  return text.slice(f.start, f.end);
}

/** A few leading characters of the finding at most, never enough to read the secret, and its length. */
export function maskedPreview(text: string, f: Finding): string {
  const length = f.end - f.start;
  const shown = text.slice(f.start, f.start + Math.min(4, Math.floor(length / 4)));
  return `${shown}${"•".repeat(8)} (${length} characters)`;
}

/** The vault reference to a secret by name. */
export function reference(name: string): string {
  return "${" + name + "}";
}

/** The text with finding `index` replaced; later findings move with the text and the replaced one is dropped. */
export function replaceFinding(
  text: string,
  findings: Finding[],
  index: number,
  replacement: string,
): { text: string; findings: Finding[] } {
  const target = findings[index];
  const shift = replacement.length - (target.end - target.start);
  return {
    text: text.slice(0, target.start) + replacement + text.slice(target.end),
    findings: findings
      .filter((_, i) => i !== index)
      .map((f) => (f.start >= target.end ? { ...f, start: f.start + shift, end: f.end + shift } : f)),
  };
}

export function removeFinding(text: string, findings: Finding[], index: number): { text: string; findings: Finding[] } {
  return replaceFinding(text, findings, index, "");
}
