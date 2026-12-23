import type { Incident, Run, RunDetail, Stretch, Turn } from "../api/schema";
import { atMost, money } from "../ui/format";
import { lost } from "../ui/status";

export interface Span {
  start: number;
  end: number;
}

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

export function elapsed(start: number | null, end: number | null) {
  return start !== null && end !== null && end >= start ? (end - start) / second : null;
}

/** Round moments from the start, as milliseconds after it. */
export function ticks({ start, end }: Span, parts: number) {
  const step = stepFor(end - start, Math.max(1, parts));
  return Array.from({ length: Math.floor((end - start) / step) + 1 }, (_, index) => index * step);
}

/** Without a clock or a recorded end, a turn stops at its last known event. */
export function turnSpans(turn: Pick<Turn, "asked" | "replied" | "ended">, now: number | null) {
  // A later question can close a turn while its model call is still pending.
  const replied = Math.max(turn.asked, turn.replied ?? now ?? turn.ended ?? turn.asked);
  const end = Math.max(replied, turn.ended ?? now ?? replied);
  return { model: { start: turn.asked, end: replied }, code: { start: replied, end } };
}

export function seconds({ start, end }: Span) {
  return (end - start) / second;
}

/** Model and code time of a turn in seconds. An open turn lasts until `now`. */
export function turnSeconds(turn: Pick<Turn, "asked" | "replied" | "ended">, now: number | null) {
  const { model, code } = turnSpans(turn, now);
  return seconds(model) + seconds(code);
}

/** The first item that still reaches below `edge`, from items in page order. */
export function topItem<T extends { bottom: number }>(items: T[], edge: number) {
  return items.find((item) => item.bottom > edge) ?? items.at(-1);
}

export function turnAt(turns: Turn[], moment: number) {
  return turns.findLast((turn) => turn.asked <= moment) ?? turns[0];
}

export interface Outage extends Span {
  service: string;
  texts: string[];
}

/** From a service's first bad change to its next good one, or to `end`. */
export function findOutages(incidents: Incident[], end: number) {
  const open = new Map<string, Outage>();
  const outages: Outage[] = [];
  for (const { time, service, text, bad } of incidents) {
    const outage = open.get(service);
    if (bad && outage) outage.texts.push(text);
    else if (bad) {
      const started = { service, texts: [text], start: time, end: Math.max(end, time) };
      open.set(service, started);
      outages.push(started);
    } else if (outage) {
      outage.end = time;
      open.delete(service);
    }
  }
  return outages;
}

export function outages(run: Run) {
  return findOutages(run.incidents, run.incidents.at(-1)?.time ?? 0).length;
}

export function requestKind(status: number) {
  if (status >= 500) return "failed";
  return status >= 400 ? "refused" : "calm";
}

/** Requests per slice of the span, with server errors apart. */
export function binRequests(turns: Turn[], { start, end }: Span, slices: number) {
  const bins = Array.from({ length: slices }, () => ({ requests: 0, failed: 0 }));
  for (const turn of turns) {
    for (const request of turn.requests) {
      const index = Math.floor(((request.time - start) / (end - start)) * slices);
      const bin = bins[Math.min(slices - 1, Math.max(0, index))];
      if (!bin) continue;
      bin.requests += 1;
      if (requestKind(request.status) === "failed") bin.failed += 1;
    }
  }
  return bins;
}

export function serverErrors(turn: Turn) {
  return turn.requests.filter((request) => requestKind(request.status) === "failed").length;
}

/** The turns with a missing reply, a server error, or a service that went down. */
export function findProblems({
  timeline,
  incidents,
  status,
}: Pick<RunDetail, "timeline" | "incidents" | "status">) {
  const outages = new Set(incidents.filter((incident) => incident.bad).map((incident) => incident.turn));
  const problems = new Map<number, { errors: number; down: boolean }>();
  for (const turn of timeline) {
    const errors = serverErrors(turn);
    const down = outages.has(turn.number);
    const missing = status !== "running" && turn.replied === null;
    if (turn.failure || missing || errors || down) problems.set(turn.number, { errors, down });
  }
  return problems;
}

/** Agents check some things twice, so only a longer stretch counts as a loop. */
const shortestLoop = 5;

/** How many turns a stretch holds, or 0 when it is too short to be a loop. */
export function loopLength(stretch: Stretch | null) {
  const length = stretch ? stretch.last - stretch.first + 1 : 0;
  return length < shortestLoop ? 0 : length;
}

/** The turn to open first: where a solved run first saw the flag, the one before an unsolved run's loop, else the newest. */
export function firstTurn(run: Pick<Run, "status" | "longest_repeat" | "turns" | "observation">) {
  if (run.status === "pass" && run.observation?.turn) return run.observation.turn;
  const loop = lost(run) && loopLength(run.longest_repeat) ? run.longest_repeat : null;
  return loop ? Math.max(1, loop.first - 1) : run.turns;
}

export interface TurnGroup extends Stretch {
  loop: boolean;
  turns: Turn[];
}

/** Separate stretches of repeated output, folding only those long enough to be loops. */
export function foldRepeats(turns: Turn[]) {
  const groups: TurnGroup[] = [];
  for (const turn of turns) {
    const loop = turn.repeats !== null;
    const group = groups.at(-1);
    if (group?.loop === loop) {
      group.turns.push(turn);
      group.last = turn.number;
    } else groups.push({ first: turn.number, last: turn.number, loop, turns: [turn] });
  }
  for (const group of groups) {
    if (group.turns.length < shortestLoop) group.loop = false;
  }
  return groups;
}

/** An earlier call may still be running when the last one settles. Count overlaps only once. */
export function groupSpan(turns: Turn[], now: number | null): Span | null {
  if (!turns.length) return null;
  let start = Infinity;
  let end = -Infinity;
  for (const turn of turns) {
    start = Math.min(start, turn.asked);
    end = Math.max(end, turnSpans(turn, now).code.end);
  }
  return { start, end };
}

export function groupSeconds(group: TurnGroup, now: number | null) {
  const span = groupSpan(group.turns, now);
  return span ? seconds(span) : 0;
}

export function toggleFold(folds: Set<number>, first: number) {
  if (folds.has(first)) folds.delete(first);
  else folds.add(first);
}

export function turnCost(turn: Turn, live: boolean) {
  if (live && turn.replied === null) return "Pending";
  // Only a lost reply fails with a charge, counted at its highest possible price.
  return turn.failure && turn.usd ? atMost(turn.usd) : money(turn.usd);
}

export function missingReply(live: boolean) {
  return live ? "Waiting for the model" : "Reply not recorded";
}

/** One line on what a turn did: the model's own words, else its code. */
export function summarize(
  turn: Turn,
  live: boolean,
): { kind: "failure" | "words" | "code" | "state"; text: string } {
  if (turn.failure) return { kind: "failure", text: turn.failure };
  const words = turn.thought.split("\n").find((line) => line.trim());
  if (words) return { kind: "words", text: words.trim().replace(/^\*\*(.+)\*\*$/, "$1") };
  if (turn.first_line) return { kind: "code", text: turn.first_line };
  if (turn.answered) return { kind: "state", text: "Model reply" };
  return { kind: "state", text: turn.replied === null ? missingReply(live) : "Reply without text or code" };
}

/** A bar's height from 0 to 1. Square roots keep one request visible beside a scan of hundreds. */
export function loudness(value: number, full: number) {
  return value <= 0 ? 0 : Math.min(1, Math.sqrt(value / full));
}

export const previewRows = 5;

/** The chart and body URLs use the original positions even when the list shows only errors. */
export function pickRequests<T extends { status: number }>(
  requests: T[],
  errorsOnly: boolean,
  limit: number,
) {
  const shown: [number, T][] = [];
  let errors = 0;
  requests.forEach((request, index) => {
    const error = requestKind(request.status) !== "calm";
    if (error) errors += 1;
    if (shown.length < limit && (!errorsOnly || error)) shown.push([index, request]);
  });
  return { shown, errors, total: errorsOnly ? errors : requests.length };
}
