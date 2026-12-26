import type { Run, StatusCounts, Stretch, Turn } from "#lib/api/schema.ts";
import { loopLength, shortestLoop } from "#lib/outcome/repeats.ts";
import { atMost, money } from "#lib/ui/format.ts";
import { lost } from "#lib/outcome/status.ts";

export interface Span {
  start: number;
  end: number;
}

const second = 1000;

export function secondsBetween(start: number | null, end: number | null) {
  return start !== null && end !== null && end >= start ? (end - start) / second : null;
}

/** Whether the model called a tool. A compaction that worked does not count, because it runs no code. */
export function hasCall(turn: Pick<Turn, "first_line" | "output_count">) {
  return turn.first_line !== "" || turn.output_count > 0;
}

/** What the model and code time of a turn follow from. */
type Timed = Pick<Turn, "asked" | "replied" | "ended" | "first_line" | "output_count">;

/** Without a clock or a recorded end, a turn stops at its last known event. */
export function turnSpans(turn: Timed, now: number | null) {
  // A later question can close a turn while its model call is still pending.
  const replied = Math.max(turn.asked, turn.replied ?? now ?? turn.ended ?? turn.asked);
  // After a reply without a call, the wait for the next question or the harness's exit is no code.
  const end = hasCall(turn) ? Math.max(replied, turn.ended ?? now ?? replied) : replied;
  return { model: { start: turn.asked, end: replied }, code: { start: replied, end } };
}

export function seconds({ start, end }: Span) {
  return (end - start) / second;
}

/** Model and code time of a turn in seconds. An open turn lasts until `now`. */
export function turnSeconds(turn: Timed, now: number | null) {
  const { model, code } = turnSpans(turn, now);
  return seconds(model) + seconds(code);
}

/** Requests whose status class is `lowest`, such as 5 for server errors, or higher. */
export function countRequests(statuses: StatusCounts, lowest = 0) {
  return Object.entries(statuses).reduce(
    (sum, [name, times]) => (Number(name[0]) >= lowest ? sum + times : sum),
    0,
  );
}

export function serverErrors(turn: Pick<Turn, "statuses">) {
  return countRequests(turn.statuses, 5);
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

/** A failed model call on one line. An error page can be long, and the turn's raw body holds all of it. */
export function modelError({ status, message }: NonNullable<Turn["failure"]>) {
  const most = 300;
  const line = message.trim().replace(/\s+/g, " ");
  const start = line.length > most ? `${line.slice(0, most)}…` : line;
  return `Model error ${status}${start && `: ${start}`}`;
}
