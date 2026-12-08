import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { doneText, listingText, type ListingStatus, memberOf, refusalText } from "@/lib/workloads";

const sshd = { name: "sshd", pid: 812, protection: "sshd" };

describe("refusalText", () => {
  it("names the protected member", () => {
    expect(refusalText("protected", "ssh.service", sshd)).toBe(
      "ssh.service runs sshd (PID 812), a protected process. Nothing was sent.",
    );
  });

  it("says a protected process runs without naming one when there is no member", () => {
    expect(refusalText("protected", "ssh.service", null)).toBe(
      "ssh.service runs a protected process. Nothing was sent.",
    );
  });

  it("has a sentence for every other refusal", () => {
    const texts: Record<string, string> = {
      members_unreadable:
        "The server hides other accounts' processes or has too many to read, so protected processes cannot be " +
        "checked. Nothing was sent.",
      reason_required: "This group asks for a reason.",
      denied: "The server refused megoo-ctl. Run the setup script on this server again.",
      unit_not_found: "systemd does not know this unit any more.",
      timeout: "The server did not answer within 60 seconds. The action may still finish; the list will show it.",
      failed: "The server reported a failure. The unit's last log lines may say why.",
    };
    for (const [detail, text] of Object.entries(texts)) {
      expect(refusalText(detail, "nginx.service", null)).toBe(text);
    }
  });

  it("falls back to the general message", () => {
    expect(refusalText("forbidden", "nginx.service", null)).toBe(messageFor("forbidden"));
    expect(refusalText("unreachable", "nginx.service", null)).toBe(messageFor("unreachable"));
  });
});

describe("doneText", () => {
  it("says what was sent and when, in local time", () => {
    expect(doneText("Restart", "cron.service", "2026-12-05T14:02:41")).toBe(
      "Restart was sent to cron.service at 14:02:41.",
    );
  });
});

describe("memberOf", () => {
  it("reads the protected member of a refusal", () => {
    expect(memberOf(new ApiError(409, "protected", { detail: "protected", member: sshd }))).toEqual(sshd);
  });

  it("is null without a member or with a malformed one", () => {
    expect(memberOf(new ApiError(409, "protected"))).toBeNull();
    expect(memberOf(new ApiError(409, "protected", { member: null }))).toBeNull();
    expect(memberOf(new ApiError(409, "protected", { member: "sshd" }))).toBeNull();
    const textPid = { name: "sshd", pid: "812", protection: "sshd" };
    expect(memberOf(new ApiError(409, "protected", { member: textPid }))).toBeNull();
    expect(memberOf(new ApiError(409, "protected", { member: { name: "sshd", pid: 812 } }))).toBeNull();
  });
});

describe("listingText", () => {
  it("says what systemd or Docker lacks", () => {
    expect(listingText("not_available", "units")).toBe("systemd is not available on this server.");
    expect(listingText("not_available", "containers")).toBe("Docker is not installed on this server.");
  });

  it("has a sentence for megoo-ctl, the worker and a timeout", () => {
    for (const what of ["units", "containers"] as const) {
      expect(listingText("denied", what)).toBe(
        "The server refused megoo-ctl. Run the setup script on this server again.",
      );
      expect(listingText("worker_unavailable", what)).toBe(
        "The logs worker is not running, so the server cannot be read.",
      );
      expect(listingText("timeout", what)).toBe("The server did not answer in time.");
    }
  });

  it("says the platform's SSH key waits for the vault", () => {
    for (const what of ["units", "containers"] as const) {
      expect(listingText("vault_unavailable", what)).toBe(
        "The platform's SSH key cannot be read right now: the vault is not answering. Try again in a moment.",
      );
    }
  });

  it("uses the general message for the other statuses", () => {
    const others: Exclude<ListingStatus, "ok">[] = ["failed", "host_key_not_pinned", "host_key_changed"];
    others.push("unreachable", "key_refused", "ssh_error");
    for (const status of others) {
      expect(listingText(status, "units")).toBe(messageFor(status));
    }
  });
});
