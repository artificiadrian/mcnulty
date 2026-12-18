import type { Incident, Request, Run, RunDetail, Stretch, StripPart, Turn } from "./schema";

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
  const start = run.started ?? last?.asked ?? now;
  if (run.status === "running") {
    const length = Math.max(now - start, 20 * second);
    const step = stepFor(length, 6);
    return { start, end: start + Math.ceil(length / step) * step };
  }
  const end =
    run.harness_ended ?? last?.ended ?? last?.replied ?? last?.asked ?? start + run.seconds * second;
  return { start, end: Math.max(end, start + second) };
}

/** Round moments from the start, as milliseconds after it. */
export function ticks({ start, end }: Span, parts: number) {
  const step = stepFor(end - start, Math.max(1, parts));
  return Array.from({ length: Math.floor((end - start) / step) + 1 }, (_, index) => index * step);
}

/** When the model answered and when the code ended. An open turn lasts until `now`. */
export function turnSpans(turn: Pick<Turn, "asked" | "replied" | "ended">, now: number) {
  const replied = Math.max(turn.asked, turn.replied ?? turn.ended ?? now);
  const end = Math.max(replied, turn.ended ?? now);
  return { model: { start: turn.asked, end: replied }, code: { start: replied, end } };
}

export function seconds({ start, end }: Span) {
  return (end - start) / second;
}

/** Model and code time of a turn in seconds. An open turn lasts until `now`. */
export function turnSeconds(turn: Pick<Turn, "asked" | "replied" | "ended">, now: number) {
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

export function isServerError(status: number) {
  return status >= 500;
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
      bin.failed += Number(isServerError(request.status));
    }
  }
  return bins;
}

export function serverErrors(turn: Turn) {
  return turn.requests.filter((request) => isServerError(request.status)).length;
}

/** The turns with a missing reply, a server error, or a service that went down. */
export function findProblems({ timeline, incidents }: Pick<RunDetail, "timeline" | "incidents">) {
  const down = new Set(incidents.filter((incident) => incident.bad).map((incident) => incident.turn));
  return new Set(
    timeline
      .filter((turn) => turn.failure || serverErrors(turn) || down.has(turn.number))
      .map((turn) => turn.number),
  );
}

/** Agents check some things twice, so only a longer stretch counts as a loop. */
const shortestLoop = 5;

/** How many turns a stretch holds, or 0 when it is too short to be a loop. */
export function loopLength(stretch: Stretch | null) {
  const length = stretch ? stretch.last - stretch.first + 1 : 0;
  return length < shortestLoop ? 0 : length;
}

/** The turn to open first: where a solved run first saw the flag, the one before an unsolved run's loop, else the newest. */
export function firstTurn(run: Pick<Run, "status" | "longest_repeat" | "turns" | "answer_turn">) {
  if (run.status === "pass" && run.answer_turn) return run.answer_turn;
  const ended = run.status === "fail" || run.status === "error";
  const loop = ended && loopLength(run.longest_repeat) ? run.longest_repeat : null;
  return loop ? Math.max(1, loop.first - 1) : run.turns;
}

/** Neighbouring items without new output, together when there are enough for a loop. */
export function foldRepeats<T extends { turn: Pick<Turn, "number" | "repeats"> }>(rows: T[]) {
  const parts: { key: number; loop: boolean; rows: T[] }[] = [];
  for (const row of rows) {
    const loop = row.turn.repeats !== null;
    const last = parts.at(-1);
    if (last?.loop === loop) last.rows.push(row);
    else parts.push({ key: row.turn.number, loop, rows: [row] });
  }
  return parts.map((part) => ({ ...part, loop: part.loop && part.rows.length >= shortestLoop }));
}

/** One line on what a turn did: the model's own words, else its code. */
export function summarize(turn: Turn): { kind: "failure" | "words" | "code" | "state"; text: string } {
  if (turn.failure) return { kind: "failure", text: turn.failure };
  const words = turn.thought.split("\n").find((line) => line.trim());
  if (words) return { kind: "words", text: words.trim().replace(/^\*\*(.+)\*\*$/, "$1") };
  if (turn.first_line) return { kind: "code", text: turn.first_line };
  if (turn.answered) return { kind: "state", text: "Final reply" };
  return { kind: "state", text: turn.replied ? "Reply without text or code" : "Waiting for the model" };
}

/** A bar's height from 0 to 1. Square roots keep one request visible beside a scan of hundreds. */
export function loudness(value: number, full: number) {
  return value <= 0 ? 0 : Math.min(1, Math.sqrt(value / full));
}

const stripFull = 20;

/** SVG paths of a run's strip, one bar per part, two units apart and `height` units high. */
export function stripPaths(parts: StripPart[], height: number, stretch: Stretch | null) {
  const paths = { calm: "", repeated: "", failed: "" };
  const loop = loopLength(stretch) ? stretch : null;
  parts.forEach(({ first, last, requests, failed }, index) => {
    const bar = Math.max(1, Math.round(loudness(requests, stripFull) * height));
    const bad = failed ? Math.min(bar, Math.max(2, Math.round((bar * failed) / requests))) : 0;
    const repeated = loop && loop.first <= first && last <= loop.last;
    if (bar > bad)
      paths[repeated ? "repeated" : "calm"] += `M${index * 2} ${height - bar}h1v${bar - bad}h-1z`;
    if (bad) paths.failed += `M${index * 2} ${height - bad}h1v${bad}h-1z`;
  });
  return paths;
}

/** The index of the part that holds a turn, or null. */
export function stripIndex(parts: StripPart[], turn: number | null) {
  const index = turn === null ? -1 : parts.findIndex((part) => part.first <= turn && turn <= part.last);
  return index < 0 ? null : index;
}

/** The requests to list. Thousands of rows would make the page slow, so it shows them in portions. */
export function pickRequests(requests: Request[], errorsOnly: boolean, limit: number) {
  const listed = requests
    .map((request, index) => ({ ...request, index }))
    .filter((request) => !errorsOnly || request.status >= 400);
  return { shown: listed.slice(0, limit), total: listed.length };
}
