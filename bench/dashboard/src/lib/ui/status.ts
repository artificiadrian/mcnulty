import type { BatchState, Ending, Run, Status } from "../api/schema";
import { count } from "./format";

export const statuses = {
  pass: { word: "Solved", color: "text-solved", tint: "bg-solved/15" },
  fail: { word: "Failed", color: "text-failed", tint: "bg-failed/15" },
  error: { word: "Errored", color: "text-errored", tint: "bg-errored/15" },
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

/** What decided the status, then whatever else happened. */
export function resultText(run: Pick<Run, "reason" | "detail">) {
  return [run.reason, run.detail].filter(Boolean).join("; ");
}

export function refusals({ proxy }: Run) {
  return proxy && proxy.capacity + proxy.log_unavailable + proxy.budget + proxy.reserved;
}

export function gradeNote(run: Run) {
  if (!run.grade || run.grade === run.status) return null;
  return `Grade ${statuses[run.grade].word.toLowerCase()} · excluded from score`;
}

const submissions = {
  correct: "Submitted",
  incorrect: "Not submitted",
  missing: "Not submitted · No report",
} satisfies Record<NonNullable<Run["submission"]>, string>;

export function submission(run: Run) {
  if (!run.has_flag || run.status === "running" || run.status === "waiting") return null;
  return run.submission ? submissions[run.submission] : "Submission unknown";
}

export const endings = {
  reply: { word: "Model reply", hint: "Last model turn contains text without a tool call" },
  stopped: { word: "Stopped", hint: "Exit 0 after a tool call or without a model reply" },
  time: { word: "Out of time", hint: "--timeout ended the run" },
  budget: { word: "Out of budget", hint: "--cents ended the run" },
  model: { word: "Model error", hint: "Last model call errored" },
  startup: { word: "Startup error", hint: "Exited before the first model call" },
  harness: { word: "Harness error", hint: "Non-zero exit" },
} satisfies Record<Ending, { word: string; hint: string }>;
