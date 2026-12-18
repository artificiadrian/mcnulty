import { z } from "zod";

// The fast mode builds functions from text, which the page's security policy forbids.
z.config({ jitless: true });

const count = z.number().int().nonnegative();
const time = z.iso.datetime({ offset: true }).transform((text) => Date.parse(text));

const settings = z.strictObject({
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
const score = z.strictObject({
  suite: z.string(),
  solved: z.number().nullable(),
  error: z.number().nullable(),
  tasks: count,
  scored: count,
});
export type Score = z.infer<typeof score>;

const batchSummary = z.strictObject({
  name: z.string(),
  live: z.boolean(),
  settings: settings.nullable(),
  scores: z.array(score),
  counts: z.record(z.string(), count),
});
export type BatchSummary = z.infer<typeof batchSummary>;
export const batchList = z.array(batchSummary);

/** Bench's own statuses. */
const savedStatus = z.enum(["pass", "fail", "error", "ungraded", "cancelled", "incomplete"]);
/** The page's statuses: Bench's own, and `running` and `waiting` for what is unfinished in a live batch. */
export const status = z.enum([...savedStatus.options, "running", "waiting"]);
export type Status = z.infer<typeof status>;

const incident = z.strictObject({
  time,
  service: z.string(),
  text: z.string(),
  bad: z.boolean(),
  turn: count.nullable(),
});
export type Incident = z.infer<typeof incident>;

/** What ended a run, as Bench saw it. `stopped` means the harness exited normally without a final reply. */
export const ending = z.enum(["reply", "stopped", "time", "budget", "model", "harness"]);
export type Ending = z.infer<typeof ending>;

const stretch = z.strictObject({ first: count, last: count });
export type Stretch = z.infer<typeof stretch>;

const stripPart = z.strictObject({ first: count, last: count, requests: count, failed: count });
export type StripPart = z.infer<typeof stripPart>;

const run = z.strictObject({
  task: z.string(),
  attempt: count,
  status,
  detail: z.string(),
  seconds: z.number(),
  usd: z.number(),
  has_flag: z.boolean(),
  /** The harness image's ID. Null when the run never got that far. */
  image: z.string().nullable(),
  /** Null when the run has no timeline: it did not start, or an older Bench ran it. */
  started: time.nullable(),
  answer_turn: count.nullable(),
  /** Whether the final reply holds the flag. Null when the suite has no flags or grading never ran. */
  submitted: z.boolean().nullable(),
  /** Null while the run goes on, after a cancellation, and without a timeline. */
  ending: ending.nullable(),
  /** The number of turns that printed only what an earlier turn had printed. */
  repeated: count,
  /** The longest stretch of turns that printed only what earlier turns had printed. */
  longest_repeat: stretch.nullable(),
  turns: count,
  /** The sum of the turns' costs. `usd` is the saved result's cost when there is one. */
  spent: z.number(),
  input_tokens: count,
  output_tokens: count,
  requests: count,
  client_errors: count,
  server_errors: count,
  incidents: z.array(incident),
  strip: z.array(stripPart),
});
export type Run = z.infer<typeof run>;

const change = z.strictObject({ before: z.number(), after: z.number() });
/** Usage needs a scored run with a timeline on both sides, so its task count can be smaller than the score's. */
const usage = z.strictObject({ shared: count, usd: change, turns: change }).nullable();

const comparison = z.strictObject({
  suites: z.array(
    z.strictObject({
      suite: z.string(),
      change: z.number(),
      error: z.number().nullable(),
      shared: count,
      usage,
    }),
  ),
  rates: z.record(z.string(), z.number()),
  usage,
});
export type Comparison = z.infer<typeof comparison>;

export const batchDetail = z.strictObject({
  name: z.string(),
  live: z.boolean(),
  settings: settings.nullable(),
  scores: z.array(score),
  runs: z.array(run),
  comparison: comparison.nullable(),
});
export type BatchDetail = z.infer<typeof batchDetail>;

/** What a turn's row and an opened turn both show. */
const turnFacts = z.strictObject({
  number: count,
  asked: time,
  replied: time.nullable(),
  ended: time.nullable(),
  usd: z.number(),
  input_tokens: count,
  output_tokens: count,
  thought: z.string(),
  /** Why the model gave no reply. */
  failure: z.string(),
  /** The first turn that printed the same output. */
  repeats: count.nullable(),
});

const turn = turnFacts.extend({
  first_line: z.string(),
  answered: z.boolean(),
  requests: z.array(z.strictObject({ time, status: count, ms: z.number().nullable() })),
});
export type Turn = z.infer<typeof turn>;

export const runDetail = run.extend({
  harness_started: time.nullable(),
  harness_ended: time.nullable(),
  exit_code: z.number().nullable(),
  timeline: z.array(turn),
  attempts: z.array(z.strictObject({ attempt: count, status: savedStatus })),
});
export type RunDetail = z.infer<typeof runDetail>;

const request = z.strictObject({
  time,
  /** Null when the request came before the traffic recorder was ready. */
  sent: z
    .strictObject({
      method: z.string(),
      host: z.string(),
      url: z.string(),
      /** The size of the whole body. Its start loads apart, from the request's own address. */
      bytes: count,
    })
    .nullable(),
  status: count,
  ms: z.number().nullable(),
  /** The response's content type, or empty. */
  type: z.string(),
  received_bytes: count,
});
export type Request = z.infer<typeof request>;

/** The start of each body: binary bodies and bodies after the first few thousand requests are empty. */
export const requestBodies = z.strictObject({ sent: z.string(), received: z.string() });

/** The start of a long text, with the size of all of it. */
const clipped = z.strictObject({ text: z.string(), lines: count, chars: count });

export const turnDetail = turnFacts.extend({
  answer: z.string(),
  calls: z.array(clipped.extend({ name: z.string() })),
  outputs: z.array(clipped),
  requests: z.array(request),
});
export type TurnDetail = z.infer<typeof turnDetail>;
