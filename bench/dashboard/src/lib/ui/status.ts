import type { BatchState, Ending, Run, Status } from "../api/schema";
import { count } from "./format";

export const statuses = {
  pass: { word: "Solved", color: "text-solved", tint: "bg-solved/15" },
  fail: { word: "Failed", color: "text-failed", tint: "bg-failed/15" },
  error: { word: "Errored", color: "text-errored", tint: "bg-errored/15" },
  ungraded: { word: "Not graded", color: "text-text", tint: "bg-text/10" },
  cancelled: { word: "Cancelled", color: "text-dim", tint: "bg-dim/10" },
  running: { word: "Running", color: "text-accent", tint: "bg-accent/10" },
  waiting: { word: "Waiting", color: "text-faint", tint: "bg-faint/10" },
  incomplete: { word: "Not finished", color: "text-faint", tint: "bg-faint/10" },
} satisfies Record<Status, { word: string; color: string; tint: string }>;

export const batchStates = {
  running: "Running",
  stopped: "Stopped early",
  completed: "Completed",
} satisfies Record<BatchState, string>;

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

/** A count from a run's timeline. Without a timeline, zero only means that nobody knows. */
export function measured(run: Pick<Run, "started">, value: number, format = count) {
  return run.started === null && !value ? "Unknown" : format(value);
}

/** One term for a run that exited before the first model call; see the README glossary. */
export const startupError = "Startup error";

/** A run that exited non-zero before it ever called the model: a startup or config failure (a stale image,
 * missing credentials, a bad argument), not model behaviour. */
export function startupFailure(run: Pick<Run, "status" | "ending" | "turns">) {
  return errored(run) && run.ending === "harness" && run.turns === 0;
}

/** What decided the status, then whatever else happened. */
export function resultText(run: Pick<Run, "reason" | "detail">) {
  return [run.reason, run.detail].filter(Boolean).join("; ");
}

export function refusals({ proxy }: Run) {
  return proxy && proxy.capacity + proxy.log_unavailable + proxy.budget;
}

export function gradeNote(run: Run) {
  if (!run.grade || run.grade === run.status) return null;
  return `Grade ${statuses[run.grade].word.toLowerCase()} · excluded from score`;
}

export function submission(run: Run) {
  if (!run.has_flag || run.status === "running" || run.status === "waiting") return null;
  if (run.submitted === null) return "Submission unknown";
  if (run.submitted) return "Submitted";
  return run.answer_present === false ? "Not submitted · No report" : "Not submitted";
}

/** `word` names an ending in lists, `sentence` beside a run's status. An empty hint means the word says it all. */
export const endings = {
  reply: {
    word: "Model reply",
    sentence: "Model reply",
    hint: "Last model turn contains text without a tool call",
  },
  stopped: {
    word: "Stopped",
    sentence: "Harness stopped",
    hint: "Exit 0 after a tool call or without a model reply",
  },
  time: { word: "Out of time", sentence: "Out of time", hint: "--timeout ended the run" },
  budget: { word: "Out of budget", sentence: "Out of budget", hint: "--cents ended the run" },
  model: { word: "Model error", sentence: "Model error", hint: "Last model call errored" },
  harness: { word: "Harness error", sentence: "Harness error", hint: "Non-zero exit" },
} satisfies Record<Ending, { word: string; sentence: string; hint: string }>;
