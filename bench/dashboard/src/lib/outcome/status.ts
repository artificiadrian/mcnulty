import type { Ending, Run, Status } from "#lib/api/schema.ts";
import { count } from "#lib/ui/format.ts";

/** `color` is for text. Icons and bars take `mark`, which may be fainter than small text can be read. */
export const statuses = {
  pass: { word: "Solved", color: "text-solved", mark: "text-solved", tint: "bg-solved/15" },
  fail: { word: "Failed", color: "text-failed", mark: "text-failed", tint: "bg-failed/15" },
  error: { word: "Errored", color: "text-errored", mark: "text-errored", tint: "bg-errored/15" },
  cancelled: { word: "Cancelled", color: "text-dim", mark: "text-dim", tint: "bg-dim/10" },
  running: { word: "Running", color: "text-accent", mark: "text-accent", tint: "bg-accent/10" },
  waiting: { word: "Waiting", color: "text-dim", mark: "text-faint", tint: "bg-faint/10" },
  incomplete: { word: "Not finished", color: "text-dim", mark: "text-faint", tint: "bg-faint/10" },
} satisfies Record<Status, { word: string; color: string; mark: string; tint: string }>;

export const statusOrder = Object.keys(statuses) as readonly Status[];

export function failed(run: Pick<Run, "status">) {
  return run.status === "fail";
}

export function errored(run: Pick<Run, "status">) {
  return run.status === "error";
}

export function lost(run: Pick<Run, "status">) {
  return failed(run) || errored(run);
}

export function unfinished(run: Pick<Run, "status">) {
  return run.status === "running" || run.status === "waiting";
}

/** What stands in for a missing fact. Only a run that ended can have lost one. */
export function missing(run: Pick<Run, "status">) {
  return unfinished(run) ? "Pending" : "Unknown";
}

/** A count from a run's timeline. Without a timeline, zero does not mean that nothing happened. */
export function measured(run: Pick<Run, "started" | "status">, value: number, format = count) {
  return run.started === null && !value ? missing(run) : format(value);
}

/** What decided the status, then whatever else happened. */
export function resultText(run: Pick<Run, "reason" | "detail">) {
  return [run.reason, run.detail].filter(Boolean).join("; ");
}

export function refusals({ proxy }: Pick<Run, "proxy">) {
  return proxy && proxy.capacity + proxy.log_unavailable + proxy.budget + proxy.reserved;
}

export function gradeNote(run: Pick<Run, "grade" | "status">) {
  if (!run.grade || run.grade === run.status) return null;
  return `Grade ${statuses[run.grade].word.toLowerCase()} · excluded from score`;
}

const submissions = {
  correct: "Submitted",
  incorrect: "Not submitted",
  missing: "Not submitted · No report",
} satisfies Record<NonNullable<Run["submission"]>, string>;

export function submission(run: Pick<Run, "has_flag" | "status" | "submission">) {
  if (!run.has_flag || unfinished(run)) return null;
  return run.submission ? submissions[run.submission] : "Submission unknown";
}

export const endings = {
  reply: { word: "Agent finished", hint: "Last model turn contains text without a tool call" },
  stopped: { word: "Stopped", hint: "Exit 0 after a tool call or without a model reply" },
  time: { word: "Out of time", hint: "--timeout ended the run" },
  budget: { word: "Out of budget", hint: "--cents ended the run" },
  model: { word: "Model error", hint: "Last model call errored" },
  startup: { word: "Startup error", hint: "Exited before the first model call" },
  harness: { word: "Harness error", hint: "Non-zero exit" },
} satisfies Record<Ending, { word: string; hint: string }>;

type StopReason = NonNullable<Run["stop_reason"]>;

/** Why the harness says it stopped. `fits` names what Bench sees when that is true. */
export const stopReasons: Record<StopReason, { word: string; fits: readonly Ending[] }> = {
  completed: { word: endings.reply.word, fits: ["reply"] },
  turn_limit: { word: "Turn limit", fits: [] },
  time_limit: { word: "Time limit", fits: ["time"] },
  cost_limit: { word: "Cost limit", fits: ["budget"] },
  context_limit: { word: "Context limit", fits: [] },
  interpreter_lost: { word: "Interpreter lost", fits: [] },
  refusal: { word: "Model refusal", fits: [] },
  incomplete: { word: "Incomplete reply", fits: [] },
  malformed: { word: "Malformed replies", fits: [] },
  // Bench's timeout stops the harness with the same signal as a cancellation.
  cancelled: { word: "Cancelled", fits: ["time"] },
  error: { word: "Error", fits: ["budget", "model", "startup", "harness"] },
};

/** What ended a run. A clean stop does not say why, so there the harness's reason counts. */
export function endingWord(ending: Ending, reported: StopReason | null) {
  return ending === "stopped" && reported ? stopReasons[reported].word : endings[ending].word;
}
