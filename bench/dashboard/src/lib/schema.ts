import { z } from "zod";

// The fast mode builds functions from text, which the page's security policy forbids.
z.config({ jitless: true });

const count = z.number().int().nonnegative();
const time = z.iso.datetime({ offset: true }).transform((text) => Date.parse(text));

const settings = z.object({
  image: z.string(),
  args: z.array(z.string()),
  cents: z.number(),
  timeout: z.number(),
  repeat: count,
  /** What the batch tries, from `bench run --name`. Empty when not given. */
  name: z.string(),
});
export type Settings = z.infer<typeof settings>;

/** `solved` and `error` are shares from 0 to 1. `error` is the standard error over tasks. */
const score = z.object({
  suite: z.string(),
  solved: z.number().nullable(),
  error: z.number().nullable(),
  tasks: count,
  scored: count,
});
export type Score = z.infer<typeof score>;

const batchSummary = z.object({
  name: z.string(),
  live: z.boolean(),
  settings: settings.nullable(),
  scores: z.array(score),
  counts: z.record(z.string(), count),
});
export type BatchSummary = z.infer<typeof batchSummary>;
export const batchList = z.array(batchSummary);

/** Bench's own statuses, and `running` and `waiting` for what is unfinished in a live batch. */
const status = z.enum(["pass", "fail", "error", "ungraded", "cancelled", "incomplete", "running", "waiting"]);
export type Status = z.infer<typeof status>;

const incident = z.object({
  time,
  service: z.string(),
  text: z.string(),
  bad: z.boolean(),
  turn: count.nullable(),
});
export type Incident = z.infer<typeof incident>;

/** What ended a run, as Bench saw it. `stopped` means the harness exited normally without a final reply. */
const ending = z.enum(["reply", "stopped", "time", "budget", "model", "harness"]);
export type Ending = z.infer<typeof ending>;

const stretch = z.object({ first: count, last: count });
export type Stretch = z.infer<typeof stretch>;

const stripPart = z.object({ first: count, last: count, requests: count, failed: count });
export type StripPart = z.infer<typeof stripPart>;

const run = z.object({
  task: z.string(),
  attempt: count,
  status,
  detail: z.string(),
  seconds: z.number(),
  usd: z.number(),
  has_flag: z.boolean(),
  /** Null when the run has no timeline: it did not start, or an older Bench ran it. */
  started: time.nullable(),
  answer_turn: count.nullable(),
  /** Whether the final reply holds the flag. Null when the suite has no flags or grading never ran. */
  submitted: z.boolean().nullable(),
  /** Null while the run goes on, after a cancellation, and without a timeline. */
  ending: ending.nullable(),
  /** The longest stretch of turns that printed only what earlier turns had printed. */
  longest_repeat: stretch.nullable(),
  turns: count,
  input_tokens: count,
  output_tokens: count,
  requests: count,
  client_errors: count,
  server_errors: count,
  incidents: z.array(incident),
  strip: z.array(stripPart),
});
export type Run = z.infer<typeof run>;

const change = z.object({ before: z.number(), after: z.number() });
/** Usage needs a scored run with a timeline on both sides, so its task count can be smaller than the score's. */
const usage = z.object({ shared: count, usd: change, turns: change }).nullable();

const comparison = z.object({
  suites: z.array(
    z.object({ suite: z.string(), change: z.number(), error: z.number().nullable(), shared: count, usage }),
  ),
  rates: z.record(z.string(), z.number()),
  usage,
});
export type Comparison = z.infer<typeof comparison>;

export const batchDetail = z.object({
  name: z.string(),
  live: z.boolean(),
  settings: settings.nullable(),
  scores: z.array(score),
  runs: z.array(run),
  comparison: comparison.nullable(),
});
export type BatchDetail = z.infer<typeof batchDetail>;

const turn = z.object({
  number: count,
  asked: time,
  replied: time.nullable(),
  ended: time.nullable(),
  usd: z.number(),
  input_tokens: count,
  output_tokens: count,
  thought: z.string(),
  failure: z.string(),
  first_line: z.string(),
  answered: z.boolean(),
  /** The first turn that printed the same output. */
  repeats: count.nullable(),
  requests: z.array(z.object({ time, status: z.number().nullable(), ms: z.number().nullable() })),
});
export type Turn = z.infer<typeof turn>;

export const runDetail = run.extend({
  harness_started: time.nullable(),
  harness_ended: time.nullable(),
  exit_code: z.number().nullable(),
  timeline: z.array(turn),
  attempts: z.array(z.object({ attempt: count, status })),
});
export type RunDetail = z.infer<typeof runDetail>;

/** A request misses its first fields when its start was never recorded. */
const request = z.object({
  time,
  method: z.string().default("?"),
  host: z.string().default(""),
  url: z.string().default("(request not recorded)"),
  /** The size of the whole body. Its start loads apart, from the request's own address. */
  sent_bytes: count.default(0),
  status: z.number().nullable().default(null),
  ms: z.number().nullable().default(null),
  type: z.string().nullable().default(null),
  received_bytes: count.default(0),
});
export type Request = z.infer<typeof request>;

/** The start of each body: binary bodies and bodies after the first few thousand requests are empty. */
export const requestBodies = z.object({ sent: z.string(), received: z.string() });

/** The start of a long text, with the size of all of it. */
const clipped = z.object({ text: z.string(), lines: count, chars: count });

export const turnDetail = z.object({
  number: count,
  asked: time,
  replied: time.nullable(),
  ended: time.nullable(),
  usd: z.number(),
  input_tokens: count,
  output_tokens: count,
  thought: z.string(),
  answer: z.string(),
  failure: z.string(),
  calls: z.array(clipped.extend({ name: z.string() })),
  outputs: z.array(clipped),
  repeats: count.nullable(),
  requests: z.array(request),
});
export type TurnDetail = z.infer<typeof turnDetail>;
