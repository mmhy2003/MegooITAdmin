import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { moveDivider, SplitPanes } from "@/components/sessions/split-panes";

const pane = (id: string) => ({ id, node: <p>{`pane ${id}`}</p> });

/** The last sizes handed to `onResize`. */
function lastSizes(onResize: ReturnType<typeof vi.fn>): number[] {
  return onResize.mock.lastCall?.[0] as number[];
}

function expectSizes(actual: number[], expected: number[]) {
  expect(actual).toHaveLength(expected.length);
  expected.forEach((size, i) => expect(actual[i]).toBeCloseTo(size));
}

describe("moveDivider", () => {
  it("moves a share from the right pane to the left one, and back", () => {
    expectSizes(moveDivider([0.5, 0.5], 0, 0.1, 0.1), [0.6, 0.4]);
    expectSizes(moveDivider([0.5, 0.5], 0, -0.1, 0.1), [0.4, 0.6]);
  });

  it("clamps so neither pane falls below the minimum", () => {
    expectSizes(moveDivider([0.5, 0.5], 0, 0.4, 0.2), [0.8, 0.2]);
    expectSizes(moveDivider([0.5, 0.5], 0, -0.4, 0.2), [0.2, 0.8]);
  });

  it("leaves a third pane untouched and returns a new array", () => {
    const sizes = [0.4, 0.3, 0.3];
    const moved = moveDivider(sizes, 1, 0.05, 0.1);
    expectSizes(moved, [0.4, 0.35, 0.25]);
    expect(moved).not.toBe(sizes);
    expect(sizes).toEqual([0.4, 0.3, 0.3]);
  });
});

describe("SplitPanes", () => {
  let restore: () => void;

  beforeEach(() => {
    restore = mockElementSize(800, 400);
    HTMLElement.prototype.setPointerCapture ??= () => {};
    HTMLElement.prototype.releasePointerCapture ??= () => {};
  });

  afterEach(() => restore());

  it("renders the panes with a separator between each two", () => {
    render(<SplitPanes panes={[pane("a"), pane("b"), pane("c")]} sizes={[0.4, 0.3, 0.3]} onResize={vi.fn()} />);
    expect(screen.getByText("pane a")).toBeInTheDocument();
    expect(screen.getByText("pane b")).toBeInTheDocument();
    expect(screen.getByText("pane c")).toBeInTheDocument();
    const separators = screen.getAllByRole("separator", { name: "Resize panes" });
    expect(separators).toHaveLength(2);
    expect(separators[0]).toHaveAttribute("aria-valuenow", "40");
    expect(separators[1]).toHaveAttribute("aria-valuenow", "70");
  });

  it("grows the first pane by a tenth when its divider is dragged 80 px right", () => {
    const onResize = vi.fn();
    render(<SplitPanes panes={[pane("a"), pane("b")]} sizes={[0.4, 0.6]} onResize={onResize} />);
    const [first] = screen.getAllByRole("separator");
    fireEvent.pointerDown(first, { pointerId: 1, clientX: 320 });
    fireEvent.pointerMove(first, { pointerId: 1, clientX: 360 });
    fireEvent.pointerMove(first, { pointerId: 1, clientX: 400 });
    expectSizes(lastSizes(onResize), [0.5, 0.5]);
    fireEvent.pointerUp(first, { pointerId: 1, clientX: 400 });
    onResize.mockClear();
    fireEvent.pointerMove(first, { pointerId: 1, clientX: 500 });
    expect(onResize).not.toHaveBeenCalled();
  });

  it("stops a pane at 240 px", () => {
    const onResize = vi.fn();
    render(<SplitPanes panes={[pane("a"), pane("b")]} sizes={[0.5, 0.5]} onResize={onResize} />);
    const separator = screen.getByRole("separator");
    fireEvent.pointerDown(separator, { pointerId: 1, clientX: 400 });
    fireEvent.pointerMove(separator, { pointerId: 1, clientX: 790 });
    expectSizes(lastSizes(onResize), [0.7, 0.3]);
    fireEvent.pointerCancel(separator, { pointerId: 1 });
  });

  it("grows the left pane by 0.05 on ArrowRight and shrinks it on ArrowLeft", () => {
    const onResize = vi.fn();
    render(<SplitPanes panes={[pane("a"), pane("b")]} sizes={[0.5, 0.5]} onResize={onResize} />);
    const separator = screen.getByRole("separator");
    separator.focus();
    expect(fireEvent.keyDown(separator, { key: "ArrowRight" })).toBe(false);
    expectSizes(lastSizes(onResize), [0.55, 0.45]);
    fireEvent.keyDown(separator, { key: "ArrowLeft" });
    expectSizes(lastSizes(onResize), [0.45, 0.55]);
  });

  it("keeps a pane's element when a neighbour is added", () => {
    const { rerender } = render(<SplitPanes panes={[pane("a")]} sizes={[1]} onResize={vi.fn()} />);
    const before = screen.getByText("pane a");
    rerender(<SplitPanes panes={[pane("a"), pane("b")]} sizes={[0.5, 0.5]} onResize={vi.fn()} />);
    expect(screen.getByText("pane a")).toBe(before);
    expect(screen.getByRole("separator")).toBeInTheDocument();
    rerender(<SplitPanes panes={[pane("z"), pane("a"), pane("b")]} sizes={[0.4, 0.3, 0.3]} onResize={vi.fn()} />);
    expect(screen.getByText("pane a")).toBe(before);
    expect(screen.getAllByRole("separator")).toHaveLength(2);
  });
});
