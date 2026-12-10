"use client";

import { useEffect, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";

/** Quotes a value for sh: inside single quotes, each ' becomes '\''. */
function shellQuote(value: string): string {
  return `'${value.replaceAll("'", `'\\''`)}'`;
}

/**
 * The command that prepares a server for the platform's key; --user only when the account is not megoo, and
 * --commands-key only when the server gets a command account.
 */
export function setupCommand(key: string, username: string, commandsKey: string | null = null): string {
  let command = `sudo sh megoo-setup.sh --from '<platform-address>' --key ${shellQuote(key)}`;
  if (username !== "megoo") command += ` --user ${shellQuote(username)}`;
  return commandsKey === null ? command : `${command} --commands-key ${shellQuote(commandsKey)}`;
}

/** The two public keys: the platform's, and the commands key (null before the executor made it). */
type Keys = { public_key: string; commands_key?: string | null };

/**
 * Tells how to let the platform sign in to a server: download the setup script, run it with the platform's
 * public key (and the account, when it is not megoo, and the commands key for a command account), then pin the host
 * key and test the connection.
 */
export function PlatformAccessCard({ username }: { username: string }) {
  const [keys, setKeys] = useState<Keys | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The label of the copy button last used, shown as copied for a moment.
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiFetch<Keys>("/ssh/public-key").then(
      (body) => {
        if (active) setKeys(body);
      },
      (e: unknown) => {
        if (active) setError(e instanceof ApiError ? e.detail : "error");
      },
    );
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (copied === null) return;
    const timer = setTimeout(() => setCopied(null), 2000);
    return () => clearTimeout(timer);
  }, [copied]);

  async function copy(label: string, text: string) {
    await navigator.clipboard.writeText(text);
    setCopied(label);
  }

  /** A text to copy: its code and a Copy button named `label`. */
  function copyable(label: string, text: string) {
    return (
      <div className="flex items-start gap-3 rounded-lg border p-3">
        <code className="font-mono break-all">{text}</code>
        <Button type="button" variant="outline" size="sm" aria-label={label} onClick={() => void copy(label, text)}>
          {copied === label ? "Copied" : "Copy"}
        </Button>
      </div>
    );
  }

  const commandsKey = keys?.commands_key ?? null;

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h3>Platform access</h3>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p>1. Get the setup script:</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button asChild variant="outline" size="sm">
            <a href="/api/ssh/setup-script" download="megoo-setup.sh">
              Download megoo-setup.sh
            </a>
          </Button>
          <span>or take backend/app/ssh/megoo-setup.sh from the repository.</span>
        </div>
        <p>2. Run it as root on the server, with the platform&apos;s address in place of &lt;platform-address&gt;:</p>
        {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
        {keys && copyable("Copy the setup command", setupCommand(keys.public_key, username))}
        {keys && commandsKey && (
          <>
            <p>With a command account:</p>
            {copyable(
              "Copy the setup command with a command account",
              setupCommand(keys.public_key, username, commandsKey),
            )}
          </>
        )}
        <p>3. Pin the host key and test the connection on this page.</p>
        {keys && (
          <>
            <p>The platform&apos;s key</p>
            {copyable("Copy the platform's key", keys.public_key)}
          </>
        )}
        {commandsKey && (
          <>
            <p>The commands key</p>
            {copyable("Copy the commands key", commandsKey)}
          </>
        )}
        <p className="text-muted-foreground">
          The script accepts the key only from that address. Limit SSH (port 22) to it in the firewall too: see
          docs/server-setup.md.
        </p>
      </CardContent>
    </Card>
  );
}
