"use client";

import { Pause, Play } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { clock, RECORDING_TEXTS } from "@/components/audit/recording-player";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  type DesktopRecording,
  fetchDesktopRecording,
  loadPlayer,
  type PlayerFactory,
  type ReplayPlayer,
} from "@/lib/desktop/replay";
import { formatBytes } from "@/lib/metrics";

/** How often the time is read again while playing, between the events that move it. */
const TICK_MS = 250;

type Phase =
  | { kind: "loading"; loaded: number }
  | { kind: "failed"; detail: string }
  | { kind: "ready"; recording: DesktopRecording };

type State = { playing: boolean; positionMs: number; durationMs: number };

/** guacamole-common-js could not be loaded (a chunk gone after a redeploy), so nothing can play. */
const PLAYER_FAILED = "player_failed";

function failedText(detail: string): string {
  if (detail === PLAYER_FAILED) return "This page could not load the player. Reload the page and try again.";
  return Object.hasOwn(RECORDING_TEXTS, detail) ? RECORDING_TEXTS[detail] : messageFor(detail);
}

/**
 * The replay of an ended desktop (mockup screen 7): it reads the whole recording, then plays it on a Guacamole
 * display scaled down to the width of its box, with play, pause and a position slider. A recording cut short plays
 * up to where it ends, and says so. Given `startAt`, ms into the recording, it seeks there once loaded.
 */
export function DesktopPlayer({
  sessionId,
  createPlayer = loadPlayer,
  startAt,
}: {
  sessionId: string;
  createPlayer?: PlayerFactory;
  startAt?: number;
}) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading", loaded: 0 });

  useEffect(() => {
    let cancelled = false;
    fetchDesktopRecording(sessionId, (loaded) => {
      if (!cancelled) setPhase({ kind: "loading", loaded });
    }).then(
      (recording) => {
        if (!cancelled) setPhase({ kind: "ready", recording });
      },
      (e: unknown) => {
        if (!cancelled) setPhase({ kind: "failed", detail: e instanceof ApiError ? e.detail : "error" });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const failed = useCallback((detail: string) => setPhase({ kind: "failed", detail }), []);

  if (phase.kind === "loading") {
    return (
      <p role="status" className="text-muted-foreground">
        {`Loading the recording…${phase.loaded > 0 ? ` ${formatBytes(phase.loaded)}` : ""}`}
      </p>
    );
  }
  if (phase.kind === "failed") return <Alert variant="destructive">{failedText(phase.detail)}</Alert>;
  return <Replay recording={phase.recording} createPlayer={createPlayer} onFailed={failed} startAt={startAt} />;
}

function Replay({
  recording,
  createPlayer,
  onFailed,
  startAt,
}: {
  recording: DesktopRecording;
  createPlayer: PlayerFactory;
  onFailed: (detail: string) => void;
  startAt?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  // Read once, when the recording has loaded and its duration is known: a later prop does not move it.
  const start = useRef(startAt);
  const player = useRef<ReplayPlayer | null>(null);
  const [state, setState] = useState<State | null>(null);

  useEffect(() => {
    const box = ref.current;
    if (box === null) return;
    let cancelled = false;
    let shown: ReplayPlayer | null = null;
    createPlayer(recording.blob).then(
      (p) => {
        if (cancelled) {
          p.dispose();
          return;
        }
        shown = p;
        player.current = p;
        const read = () => setState({ playing: p.playing(), positionMs: p.position(), durationMs: p.duration() });
        const fit = () => {
          const width = p.display.getWidth();
          if (width > 0 && box.clientWidth > 0) p.display.scale(Math.min(box.clientWidth / width, 1));
        };
        p.onprogress = read;
        p.onchange = read;
        p.onload = () => {
          if (start.current !== undefined) p.seek(Math.min(start.current, p.duration()));
          start.current = undefined;
          read();
        };
        p.onerror = () => onFailed("not_a_recording");
        p.display.onresize = fit;
        box.replaceChildren(p.display.getElement());
        fit();
        read();
      },
      () => {
        if (!cancelled) onFailed(PLAYER_FAILED);
      },
    );
    return () => {
      cancelled = true;
      player.current = null;
      shown?.dispose();
    };
  }, [recording, createPlayer, onFailed]);

  const playing = state?.playing === true;
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => {
      const p = player.current;
      if (p !== null) setState((s) => s && { ...s, playing: p.playing(), positionMs: p.position() });
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [playing]);

  return (
    <section aria-label="Recording" className="space-y-3">
      {!recording.complete && (
        <Alert variant="destructive">
          This recording is damaged: it plays up to the last piece that could be read.
        </Alert>
      )}
      {state && (
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3 rounded-lg border bg-card px-4 py-2 text-sm">
          <Button
            size="sm"
            variant="outline"
            onClick={() => (state.playing ? player.current?.pause() : player.current?.play())}
          >
            {state.playing ? <Pause aria-hidden /> : <Play aria-hidden />}
            {state.playing ? "Pause" : "Play"}
          </Button>
          <div className="flex min-w-48 flex-1 items-center gap-3">
            <input
              type="range"
              aria-label="Position"
              min={0}
              max={state.durationMs}
              value={state.positionMs}
              onChange={(e) => player.current?.seek(Number(e.target.value))}
              className="flex-1 accent-primary"
            />
            <span className="font-mono tabular-nums text-muted-foreground">
              {`${clock(state.positionMs)} / ${clock(state.durationMs)}`}
            </span>
          </div>
        </div>
      )}
      <div ref={ref} data-testid="desktop-replay" className="w-full overflow-hidden rounded-lg border bg-black" />
    </section>
  );
}
