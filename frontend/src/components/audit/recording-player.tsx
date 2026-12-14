"use client";

import { Pause, Play } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { formatBytes } from "@/lib/metrics";
import { readRecording, type Recording } from "@/lib/recording/format";
import { typedLines } from "@/lib/recording/keys";
import { RecordingPlayer as Player, type PlayerState, type Speed } from "@/lib/recording/player";
import { fetchRecording } from "@/lib/remote-sessions";
import { createViewXterm, type ViewTerminalFactory } from "@/lib/terminal/xterm";

/** Why a recording does not play: the replay route's refusals, and a stream that is not a recording. */
export const RECORDING_TEXTS: Record<string, string> = {
  undecryptable: "This recording cannot be read: its key does not open in the vault.",
  vault_unavailable: "This recording cannot be opened right now: the vault is not answering. Try again in a moment.",
  recording_deleted: "This recording was deleted after the group's retention.",
  not_recorded: "This session was not recorded.",
  still_live: "You can replay this session after it ends.",
  not_a_recording: "This recording cannot be read.",
};

const SPEEDS: Speed[] = [1, 2, 4];

/** How often the time is read again while playing, between the events that move it. */
const TICK_MS = 250;

/** A playback time as m:ss, in whole seconds passed. */
export function clock(ms: number): string {
  const whole = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

type Phase = { kind: "loading"; loaded: number } | { kind: "failed"; detail: string } | { kind: "ready"; recording: Recording };

/**
 * The replay of an ended session: it reads the whole recording, then plays its output into a read-only terminal of
 * the recorded size, in a pane that scrolls when that is wider. Typed input is listed only when switched on. Given
 * `startAt`, ms into the recording, it starts there.
 */
export function RecordingPlayer({
  sessionId,
  createTerminal = createViewXterm,
  startAt,
}: {
  sessionId: string;
  createTerminal?: ViewTerminalFactory;
  startAt?: number;
}) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading", loaded: 0 });

  useEffect(() => {
    let cancelled = false;
    fetchRecording(sessionId, (loaded) => {
      if (!cancelled) setPhase({ kind: "loading", loaded });
    }).then(
      (bytes) => {
        if (cancelled) return;
        try {
          setPhase({ kind: "ready", recording: readRecording(bytes) });
        } catch {
          setPhase({ kind: "failed", detail: "not_a_recording" });
        }
      },
      (e: unknown) => {
        if (!cancelled) setPhase({ kind: "failed", detail: e instanceof ApiError ? e.detail : "error" });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  if (phase.kind === "loading") {
    return (
      <p role="status" className="text-muted-foreground">
        {`Loading the recording…${phase.loaded > 0 ? ` ${formatBytes(phase.loaded)}` : ""}`}
      </p>
    );
  }
  if (phase.kind === "failed") {
    const text = Object.hasOwn(RECORDING_TEXTS, phase.detail) ? RECORDING_TEXTS[phase.detail] : messageFor(phase.detail);
    return <Alert variant="destructive">{text}</Alert>;
  }
  return <Replay recording={phase.recording} createTerminal={createTerminal} startAt={startAt} />;
}

function Replay({
  recording,
  createTerminal,
  startAt,
}: {
  recording: Recording;
  createTerminal: ViewTerminalFactory;
  startAt?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  // Read once, when the player is first made: a later prop does not move it.
  const start = useRef(startAt);
  const player = useRef<Player | null>(null);
  const [state, setState] = useState<PlayerState | null>(null);
  const [showTyped, setShowTyped] = useState(false);
  const typed = useMemo(() => typedLines(recording.events), [recording]);
  const ids = useId();

  useEffect(() => {
    const el = ref.current;
    if (el === null) return;
    let cancelled = false;
    let dispose: (() => void) | null = null;
    void createTerminal().then((handle) => {
      if (cancelled) {
        handle.dispose();
        return;
      }
      handle.terminal.open(el);
      const p = new Player(handle.terminal, recording, setState);
      player.current = p;
      if (start.current !== undefined) p.seek(Math.min(start.current, p.state().durationMs));
      start.current = undefined;
      dispose = () => {
        p.dispose();
        handle.dispose();
      };
      setState(p.state());
    });
    return () => {
      cancelled = true;
      player.current = null;
      dispose?.();
    };
  }, [recording, createTerminal]);

  const playing = state?.playing === true;
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => {
      if (player.current !== null) setState(player.current.state());
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [playing]);

  return (
    <section aria-label="Recording" className="space-y-3">
      {!recording.complete && (
        <Alert variant="destructive">{`The recording is damaged after ${clock(recording.damagedAtMs ?? 0)}.`}</Alert>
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
          <RadioGroup
            aria-label="Speed"
            value={String(state.speed)}
            onValueChange={(v) => player.current?.setSpeed(Number(v) as Speed)}
            className="flex items-center gap-3"
          >
            {SPEEDS.map((speed) => (
              <div key={speed} className="flex items-center gap-1.5">
                <RadioGroupItem id={`${ids}-speed-${speed}`} value={String(speed)} />
                <Label htmlFor={`${ids}-speed-${speed}`} className="font-normal">
                  {`${speed}×`}
                </Label>
              </div>
            ))}
          </RadioGroup>
          <div className="flex items-center gap-2">
            <Switch
              id={`${ids}-skip-idle`}
              checked={state.skipIdle}
              onCheckedChange={(on) => player.current?.setSkipIdle(on)}
            />
            <Label htmlFor={`${ids}-skip-idle`} className="font-normal">
              Skip idle time
            </Label>
          </div>
          <div className="flex items-center gap-2">
            <Switch id={`${ids}-typed`} checked={showTyped} onCheckedChange={setShowTyped} />
            <Label htmlFor={`${ids}-typed`} className="font-normal">
              Typed input
            </Label>
          </div>
        </div>
      )}
      <div className="overflow-auto rounded-lg border bg-background p-2">
        <div ref={ref} data-testid="terminal" className="w-max" />
      </div>
      {showTyped &&
        (typed.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing was typed.</p>
        ) : (
          <ol aria-label="Typed input" className="space-y-1 rounded-lg border bg-card px-4 py-2 text-sm">
            {typed.map((line, i) => (
              <li key={i} className="flex gap-4">
                <time className="font-mono tabular-nums text-muted-foreground">{clock(line.t)}</time>
                <span className="font-mono break-all whitespace-pre-wrap">{line.text}</span>
              </li>
            ))}
          </ol>
        ))}
    </section>
  );
}
