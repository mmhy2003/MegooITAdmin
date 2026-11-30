"use client";

import { TriangleAlertIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ApiError } from "@/lib/api";
import { fileErrorText, formatBytes, readText, saveText, type TextSaved } from "@/lib/terminal/files";
import { cn } from "@/lib/utils";

type Props = {
  sessionId: string;
  path: string;
  onClose: () => void;
  onSaved: (saved: TextSaved) => void;
  onDownload: (path: string) => void;
};

/** The file as it is on the server: the hash a save expects, and the text the edits are compared with. */
type Opened = { sha256: string; size: number; crlf: boolean; original: string };

/** Refusals of the load that a download still gets past. */
const DOWNLOAD_INSTEAD = new Set(["too_large", "not_text"]);

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

/**
 * A plain text editor for one file of a live terminal (mockup screen 2). It keeps the file's CRLF line endings,
 * and a save is refused when the file changed on the server since it was opened, unless the person overwrites it.
 */
export function FileEditorDialog({ sessionId, path, onClose, onSaved, onDownload }: Props) {
  const name = path.slice(path.lastIndexOf("/") + 1);
  const [opened, setOpened] = useState<Opened | null>(null);
  const [text, setText] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  // Bumped by Reload, so the effect reads the file again.
  const [reads, setReads] = useState(0);
  const dirty = opened !== null && text !== opened.original;

  useEffect(() => {
    let live = true;
    readText(sessionId, path).then(
      (file) => {
        if (!live) return;
        const crlf = file.content.includes("\r\n");
        const shown = crlf ? file.content.replaceAll("\r\n", "\n") : file.content;
        setOpened({ sha256: file.sha256, size: file.size, crlf, original: shown });
        setText(shown);
      },
      (e: unknown) => live && setLoadError(detailOf(e)),
    );
    return () => {
      live = false;
    };
  }, [sessionId, path, reads]);

  function reload() {
    setOpened(null);
    setConflict(false);
    setSaveError(null);
    setReads((n) => n + 1);
  }

  async function save(overwrite: boolean) {
    if (opened === null) return;
    setBusy(true);
    setSaveError(null);
    setConflict(false);
    const content = opened.crlf ? text.replaceAll("\n", "\r\n") : text;
    try {
      const saved = await saveText(sessionId, { path, content, expected_sha256: opened.sha256, overwrite });
      setOpened({ ...opened, sha256: saved.sha256, size: saved.size, original: text });
      onSaved(saved);
    } catch (e) {
      const detail = detailOf(e);
      if (detail === "changed_on_server") setConflict(true);
      // The file already holds this text.
      else if (detail === "no_change") setOpened({ ...opened, original: text });
      else setSaveError(fileErrorText(detail));
    }
    setBusy(false);
  }

  function requestClose() {
    if (dirty) setAsking(true);
    else onClose();
  }

  return (
    <Dialog open onOpenChange={(open) => !open && requestClose()}>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Edit {name}</DialogTitle>
          <DialogDescription className="font-mono break-all">{path}</DialogDescription>
        </DialogHeader>
        {opened === null && loadError === null && <p className="text-sm text-muted-foreground">Loading…</p>}
        {loadError !== null && DOWNLOAD_INSTEAD.has(loadError) && (
          <Alert className="border-amber text-amber-ink">
            <TriangleAlertIcon aria-hidden />
            <AlertTitle>This file cannot be edited here</AlertTitle>
            <AlertDescription className="text-amber-ink">
              <p>{fileErrorText(loadError)}</p>
              <Button variant="outline" size="sm" onClick={() => onDownload(path)}>
                Download
              </Button>
            </AlertDescription>
          </Alert>
        )}
        {loadError !== null && !DOWNLOAD_INSTEAD.has(loadError) && (
          <Alert variant="destructive">{fileErrorText(loadError)}</Alert>
        )}
        {opened !== null && (
          <>
            <div className="flex flex-wrap gap-2">
              <Badge variant="outline">{opened.crlf ? "CRLF" : "LF"}</Badge>
              <Badge variant="outline">UTF-8</Badge>
              <Badge variant="outline">{formatBytes(opened.size)}</Badge>
            </div>
            <textarea
              aria-label={`Content of ${name}`}
              spellCheck={false}
              rows={20}
              className={cn(
                "font-mono",
                "w-full min-w-0 resize-y rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-xs outline-none dark:bg-input/30",
                "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
              )}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </>
        )}
        {conflict && (
          <Alert className="border-amber text-amber-ink">
            <TriangleAlertIcon aria-hidden />
            <AlertTitle>This file changed on the server since you opened it</AlertTitle>
            <AlertDescription className="text-amber-ink">
              <p>Overwrite it with your text, or reload it and lose your edits.</p>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" disabled={busy} onClick={() => save(true)}>
                  Overwrite
                </Button>
                <Button variant="outline" size="sm" disabled={busy} onClick={reload}>
                  Reload
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}
        {saveError && <Alert variant="destructive">{saveError}</Alert>}
        {asking && (
          <Alert className="border-amber text-amber-ink">
            <TriangleAlertIcon aria-hidden />
            <AlertTitle>Discard your changes?</AlertTitle>
            <AlertDescription className="text-amber-ink">
              <div className="flex gap-2">
                <Button variant="destructive" size="sm" onClick={onClose}>
                  Discard
                </Button>
                <Button variant="outline" size="sm" onClick={() => setAsking(false)}>
                  Keep editing
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}
        {opened !== null && (
          <DialogFooter>
            <Button disabled={!dirty || busy} onClick={() => save(false)}>
              Save
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}
