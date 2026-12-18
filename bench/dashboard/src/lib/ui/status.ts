import type { Ending, Status } from "../api/schema";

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

/** `word` names an ending in lists, `sentence` beside a run's status. An empty hint means the word says it all. */
export const endings = {
  reply: { word: "Wrong answer", sentence: "Final reply", hint: "Final reply without the flag" },
  stopped: {
    word: "No reply",
    sentence: "Harness exited without a final reply",
    hint: "Exit 0, no final reply",
  },
  time: { word: "Out of time", sentence: "Out of time", hint: "--timeout ended the run" },
  budget: { word: "Out of budget", sentence: "Out of budget", hint: "--cents ended the run" },
  model: { word: "Model error", sentence: "Model error", hint: "Last model call errored" },
  harness: { word: "Harness error", sentence: "Harness error", hint: "Non-zero exit" },
} satisfies Record<Ending, { word: string; sentence: string; hint: string }>;
