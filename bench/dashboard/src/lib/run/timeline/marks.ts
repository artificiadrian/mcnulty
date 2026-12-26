import type { Span } from "#lib/run/turns.ts";
import type { Bar } from "./scale";

/** The text of a line in the chart, in pixels. */
export interface LabelSize {
  /** The space the text needs beside its line, with the gap. */
  room: number;
  /** The space between line and text. */
  gap: number;
}

export type Side = "left" | "right";

/** The part of the label row that a label and its line cover. */
export interface Stretch {
  start: number;
  end: number;
}

/** A label turns to the line's left side where the right has no room. */
export function sideOf(x: number, room: number, width: number): Side {
  return x > width - room ? "left" : "right";
}

export function labelStretch(x: number, room: number, side: Side): Stretch {
  return side === "left" ? { start: x - room, end: x } : { start: x, end: x + room };
}

const overlap = (one: Stretch, other: Stretch) => one.start < other.end && other.start < one.end;

/** The side of each line that has room for its label, or null where the label must give way. Labels never cover each
 * other, a neighbouring line or what is `taken`. */
export function placeLabels(lines: number[], room: number, taken: Stretch[], width: number) {
  const used = [...taken];
  return lines.map((x, index) => {
    const side = (["right", "left"] as const).find((choice) => {
      const label = labelStretch(x, room, choice);
      return (
        label.start >= 0 &&
        label.end <= width &&
        !used.some((other) => overlap(label, other)) &&
        !lines.some((line, at) => at !== index && line >= label.start && line <= label.end)
      );
    });
    if (side) used.push(labelStretch(x, room, side));
    return side ?? null;
  });
}

/** An empty block for a chart as in `spanPath`. Its edges sit between two pixels, so its one pixel lines stay sharp. */
export function outline(span: Span, start: number, scale: number, { top, height }: Bar) {
  const edge = (moment: number) => Math.floor((moment - start) * scale) + 0.5;
  const right = edge(span.end);
  // The shortest block still shows both sides.
  const left = Math.min(edge(span.start), right - 2);
  return { left, right, top: top + 0.5, width: right - left, height: height - 1 };
}
