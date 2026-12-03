"use client";

import { useRef, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

/** The narrowest a pane may be made, in pixels. */
export const MIN_PANE_PX = 240;
/** The share of the whole that one arrow key moves a divider by. */
export const KEY_STEP = 0.05;

/**
 * Moves `delta` (a share of the whole) from pane `index + 1` to pane `index`, or the other way when negative, clamped
 * so neither falls below `min`. The other panes keep their sizes. Returns a new array.
 */
export function moveDivider(sizes: number[], index: number, delta: number, min: number): number[] {
  const left = sizes[index];
  const right = sizes[index + 1];
  const moved = Math.min(Math.max(delta, -Math.max(0, left - min)), Math.max(0, right - min));
  const next = [...sizes];
  next[index] = left + moved;
  next[index + 1] = right - moved;
  return next;
}

type Drag = { index: number; startX: number; startSizes: number[] };

/**
 * Columns side by side, `sizes` being each one's share of the row, with a divider between each two that is dragged or
 * moved with the arrow keys. Panes and dividers are one flat keyed list, so adding or removing a neighbour never
 * remounts a pane (a terminal or a desktop would lose its screen).
 */
export function SplitPanes({
  panes,
  sizes,
  onResize,
}: {
  panes: { id: string; node: ReactNode }[];
  sizes: number[];
  onResize: (sizes: number[]) => void;
}) {
  const row = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const width = () => row.current?.getBoundingClientRect().width || 1;

  const onPointerDown = (index: number) => (event: PointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { index, startX: event.clientX, startSizes: sizes };
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (current === null) return;
    const total = width();
    const delta = (event.clientX - current.startX) / total;
    onResize(moveDivider(current.startSizes, current.index, delta, MIN_PANE_PX / total));
  };
  const onPointerEnd = () => {
    drag.current = null;
  };
  const onKeyDown = (index: number) => (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowLeft" ? -KEY_STEP : event.key === "ArrowRight" ? KEY_STEP : 0;
    if (step === 0) return;
    event.preventDefault();
    onResize(moveDivider(sizes, index, step, MIN_PANE_PX / width()));
  };

  const total = sizes.reduce((sum, size) => sum + size, 0) || 1;
  const items: ReactNode[] = [];
  let before = 0;
  panes.forEach((pane, i) => {
    if (i > 0) {
      items.push(
        <div
          key={`sep-${pane.id}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize panes"
          aria-valuenow={Math.round((before / total) * 100)}
          aria-valuemin={0}
          aria-valuemax={100}
          tabIndex={0}
          className="group flex w-1.5 shrink-0 cursor-col-resize touch-none justify-center outline-none"
          onPointerDown={onPointerDown(i - 1)}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          onKeyDown={onKeyDown(i - 1)}
        >
          <div className="w-px bg-border group-hover:bg-ring group-focus-visible:bg-ring" />
        </div>,
      );
    }
    items.push(
      <div
        key={pane.id}
        className="flex min-w-0 flex-col"
        style={{ flexGrow: sizes[i], flexBasis: 0, minWidth: MIN_PANE_PX }}
      >
        {pane.node}
      </div>,
    );
    before += sizes[i] ?? 0;
  });

  return (
    <div ref={row} className="flex min-h-0 flex-1">
      {items}
    </div>
  );
}
