import type { RunDetail, TrafficSlice, Turn } from "#lib/api/schema.ts";
import type { Span } from "#lib/run/turns.ts";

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

/** Requests per slice of the span, with server errors apart. */
export function binRequests(traffic: TrafficSlice[], { start, end }: Span, slices: number) {
  const bins = Array.from({ length: slices }, () => ({ requests: 0, failed: 0 }));
  for (const { time, requests, failed } of traffic) {
    const index = Math.floor(((time - start) / (end - start)) * slices);
    const bin = bins[Math.min(slices - 1, Math.max(0, index))];
    if (!bin) continue;
    bin.requests += requests;
    bin.failed += failed;
  }
  return bins;
}

export function turnAt(turns: Turn[], moment: number) {
  return turns.findLast((turn) => turn.asked <= moment) ?? turns[0];
}
