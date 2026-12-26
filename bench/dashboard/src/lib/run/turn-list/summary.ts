import type { RunDetail, Turn } from "#lib/api/schema.ts";
import { missingReply, serverErrors } from "#lib/run/turns.ts";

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

/** One line on what a turn did: the model's own words, else its code. */
export function summarize(
  turn: Turn,
  live: boolean,
): { kind: "failure" | "words" | "code" | "state"; text: string } {
  if (turn.failure) return { kind: "failure", text: `${turn.failure.status}: ${turn.failure.message}` };
  const words = turn.thought.split("\n").find((line) => line.trim());
  if (words) return { kind: "words", text: words.trim().replace(/^\*\*(.+)\*\*$/, "$1") };
  if (turn.compaction) return { kind: "state", text: "Context shortened" };
  if (turn.first_line) return { kind: "code", text: turn.first_line };
  if (turn.answered) return { kind: "state", text: "Model reply" };
  return { kind: "state", text: turn.replied === null ? missingReply(live) : "Reply without text or code" };
}
