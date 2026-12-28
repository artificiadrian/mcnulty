import type { RunDetail, TrafficSlice, Turn } from "#lib/api/schema.ts";
import type { Span } from "#lib/run/turns.ts";
import { loudness } from "#lib/ui/chart.ts";

const second = 1000;
const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 43200, 86400].map(
  (value) => value * second,
);

function stepFor(length: number, parts: number) {
  return steps.find((step) => length / step <= parts) ?? Math.ceil(length / parts / 86400e3) * 86400e3;
}

/** The time the run's chart covers. While it runs, the end is rounded up, so marks stay in place between updates. */
export function coverage(run: RunDetail, now: number): Span {
  const last = run.timeline.at(-1);
  const start = run.started ?? run.timeline[0]?.asked ?? now;
  // A concurrent reply can settle after harness exit and out of turn order.
  const latest = run.timeline.reduce(
    (time, turn) => Math.max(time, turn.asked, turn.replied ?? turn.asked, turn.ended ?? turn.asked),
    run.observation?.time ?? start,
  );
  if (run.status === "running") {
    const length = Math.max(now - start, latest - start, 20 * second);
    const step = stepFor(length, 6);
    return { start, end: start + Math.ceil(length / step) * step };
  }
  const end =
    run.harness_ended ?? last?.ended ?? last?.replied ?? last?.asked ?? start + run.seconds * second;
  return { start, end: Math.max(end, latest, start + second) };
}

/** Round moments from the start, as milliseconds after it. */
export function ticks({ start, end }: Span, parts: number) {
  const step = stepFor(end - start, Math.max(1, parts));
  return Array.from({ length: Math.floor((end - start) / step) + 1 }, (_, index) => index * step);
}

type Bin = ReturnType<typeof binTraffic>[number];

/** Requests per slice of the span, with server errors and callbacks apart. */
export function binTraffic(traffic: TrafficSlice[], { start, end }: Span, slices: number) {
  const bins = Array.from({ length: slices }, () => ({ requests: 0, failed: 0, callbacks: 0 }));
  for (const { time, requests, failed, callbacks } of traffic) {
    const index = Math.floor(((time - start) / (end - start)) * slices);
    const bin = bins[Math.min(slices - 1, Math.max(0, index))];
    if (!bin) continue;
    bin.requests += requests;
    bin.failed += failed;
    bin.callbacks += callbacks;
  }
  return bins;
}

export function turnAt(turns: Turn[], moment: number) {
  return turns.findLast((turn) => turn.asked <= moment) ?? turns[0];
}

/** The part of the chart that a lane fills, in pixels from the top. */
export interface Bar {
  top: number;
  height: number;
}

/** One block per span, for a chart that begins at `start` and draws `scale` pixels per millisecond. */
export function spanPath(spans: Span[], start: number, scale: number, { top, height }: Bar) {
  return spans
    .map((span) => {
      // Neighbours stay apart by one pixel as long as both can be seen.
      const size = Math.max(0.75, (span.end - span.start) * scale - 1).toFixed(2);
      return `M${((span.start - start) * scale).toFixed(2)} ${top}h${size}v${height}h-${size}z`;
    })
    .join("");
}

/** A column per slice, `slice` pixels wide, with its server errors at the foot in a path of their own. */
export function requestPaths(bins: Bin[], slice: number, { top, height }: Bar) {
  const busiest = Math.max(10, ...bins.map((bin) => bin.requests));
  const paths = { calm: "", failed: "" };
  const floor = top + height;
  bins.forEach((bin, index) => {
    if (!bin.requests) return;
    const size = Math.max(2, loudness(bin.requests, busiest) * height);
    const bad = bin.failed ? Math.max(3, (size * bin.failed) / bin.requests) : 0;
    const left = index * slice;
    if (size > bad) paths.calm += `M${left} ${floor - size}h${slice - 1}v${size - bad}h-${slice - 1}z`;
    if (bad) paths.failed += `M${left} ${floor - bad}h${slice - 1}v${bad}h-${slice - 1}z`;
  });
  return paths;
}

/** A mark in each slice in which a callback arrived. Its size stays the same, because the lane says when, not how many. */
export function callbackPath(bins: Bin[], slice: number, { top, height }: Bar) {
  return bins
    .map((bin, index) =>
      bin.callbacks ? `M${index * slice} ${top}h${slice - 1}v${height}h-${slice - 1}z` : "",
    )
    .join("");
}
