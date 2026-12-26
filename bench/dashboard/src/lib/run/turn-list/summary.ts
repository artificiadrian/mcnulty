import type { RunDetail, Turn } from "#lib/api/schema.ts";
import { missingReply, modelError, serverErrors } from "#lib/run/turns.ts";
import { plainLine } from "#lib/ui/markdown/plain.ts";

export interface Problem {
  /** Requests that the target answered with a 5xx status. */
  errors: number;
  down: boolean;
}

/** The turns with a missing reply, a server error, or a service that went down. */
export function findProblems({
  timeline,
  incidents,
  status,
}: Pick<RunDetail, "timeline" | "incidents" | "status">) {
  const outages = new Set(incidents.filter((incident) => incident.bad).map((incident) => incident.turn));
  const problems = new Map<number, Problem>();
  for (const turn of timeline) {
    const errors = serverErrors(turn);
    const down = outages.has(turn.number);
    const missing = status !== "running" && turn.replied === null;
    if (turn.failure || missing || errors || down) problems.set(turn.number, { errors, down });
  }
  return problems;
}

/** What a turn has to do with the flag. The first observation has an "origin" even when no flag is recorded. */
export function flagAt({ observation, has_flag }: Pick<RunDetail, "observation" | "has_flag">, turn: number) {
  if (observation?.turn !== turn) return null;
  return has_flag ? "observed" : "origin";
}

/** The first line of the model's reasoning without its Markdown marks, or empty. */
export function titleOf(thought: string) {
  return plainLine(thought.split("\n").find((line) => line.trim()) ?? "");
}

/** One line on what a turn did: a failure, else its `title`, else its code. A compaction has a row of its own. */
export function summarize(
  turn: Turn,
  title: string,
  live: boolean,
): { kind: "failure" | "words" | "code" | "state"; text: string } {
  if (turn.failure) return { kind: "failure", text: modelError(turn.failure) };
  if (turn.rejected) return { kind: "state", text: "Compaction rejected" };
  if (title) return { kind: "words", text: title };
  if (turn.first_line) return { kind: "code", text: turn.first_line };
  if (turn.answered) return { kind: "state", text: "Model reply" };
  return { kind: "state", text: turn.replied === null ? missingReply(live) : "Reply without text or code" };
}

/** What every row of the list gets about its turn. */
export interface ListedTurn {
  turn: Turn;
  problem?: Problem;
  /** Null for a run that has ended. */
  now: number | null;
  /** Whether the reader is at this turn. */
  current: boolean;
  flag: ReturnType<typeof flagAt>;
  onjump: (turn: number) => void;
}
