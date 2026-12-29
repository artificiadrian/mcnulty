import { z } from "zod";

// The fast mode builds functions from text, which the page's security policy forbids.
z.config({ jitless: true });

const count = z.number().int().nonnegative();
const time = z.iso.datetime({ offset: true }).transform((text) => Date.parse(text));

const revision = z
  .string()
  .regex(/^[a-f0-9]{64}$/)
  .nullable();
const rates = { fresh: count, cached: count, written: count, output: count };
/** In billionths of a USD per token. */
const pricing = z.strictObject({
  ...rates,
  long_context: z.strictObject({ ...rates, above: count }).nullable(),
});
/** Bench's code and prices while a batch ran. */
const version = z.strictObject({
  commit: z.string().nullable(),
  patched: z.boolean(),
  digest: z.string(),
  prices: z.record(z.string(), pricing),
  /** Whether the agent could check a flag during a run. */
  flag_check: z.boolean(),
});
export type Version = z.infer<typeof version>;
const settings = z.strictObject({
  image: z.string(),
  args: z.array(z.string()),
  cents: z.number(),
  timeout: z.number(),
  repeat: count,
  runtime: z.string().nullable(),
  versions: z.array(version),
  revisions: z.array(z.strictObject({ suite: z.string(), commit: z.string().nullable() })),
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

export const batchState = z.enum(["running", "stopped", "completed"]);
export type BatchState = z.infer<typeof batchState>;

const batchRow = z.strictObject({
  name: z.string(),
  state: batchState,
  settings: settings.nullable(),
  scores: z.array(score),
});

/** Bench's own statuses. */
const savedStatus = z.enum(["pass", "fail", "error", "cancelled", "incomplete"]);
const spending = z.strictObject({
  usd: z.number().nonnegative(),
  lost_usd: z.number().nonnegative(),
  unknown: count,
  runs: count,
});

const batchSummary = z
  .strictObject({
    batch: batchRow,
    counts: z.partialRecord(savedStatus, count),
    spending,
    seconds: z.number().nonnegative(),
  })
  .transform(({ batch, ...summary }) => ({ ...batch, ...summary }));
export type BatchSummary = z.infer<typeof batchSummary>;
export const batchList = z.array(batchSummary);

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

/** What ended a run, as Bench saw it. `reply` describes model text alone. */
export const ending = z.enum(["reply", "stopped", "time", "budget", "model", "startup", "harness"]);
export type Ending = z.infer<typeof ending>;

export const stopReason = z.enum([
  "completed",
  "turn_limit",
  "time_limit",
  "cost_limit",
  "context_limit",
  "interpreter_lost",
  "refusal",
  "incomplete",
  "malformed",
  "cancelled",
  "error",
]);

/** Which record held the flag first. */
export const flagSource = z.enum(["request", "response", "output", "refusal"]);

const stretch = z.strictObject({ first: count, last: count });
export type Stretch = z.infer<typeof stretch>;

const stripPart = z.strictObject({ first: count, last: count, requests: count, failed: count });
export type StripPart = z.infer<typeof stripPart>;

/** What puts a whole timeline in doubt. */
export const problem = z.enum(["missing", "unreadable", "empty", "incomplete"]);

/** Equal gaps in what Bench recorded. `samples` holds the exact reports, without those that differ only in numbers. */
const gapLine = z.strictObject({
  kind: z.enum([
    "requests",
    "packets",
    "details",
    "responses",
    "traffic",
    "model",
    "services",
    "gateway",
    "output",
    "timeline",
    "other",
  ]),
  count,
  samples: z.array(z.string()),
});
export type GapLine = z.infer<typeof gapLine>;

const runFacts = z.strictObject({
  started: time.nullable(),
  problem: problem.nullable(),
  /** How much could not be recorded. */
  gaps: count,
  /** Whether `turns` counts all turns. */
  complete: z.boolean(),
  observation: z
    .strictObject({
      time,
      turn: count.nullable(),
      source: flagSource.nullable(),
      spent: z.number().nullable(),
      uncertain: z.boolean(),
    })
    .nullable(),
  /** Null while the run goes on, after a cancellation, and without a timeline. */
  ending: ending.nullable(),
  /** The longest stretch of turns that printed only what earlier turns had printed. */
  longest_repeat: stretch.nullable(),
  turns: count,
  /** The latest known proxy subtotal. `usd` is the saved final charge when available. */
  spent: z.number(),
  input_tokens: count,
  output_tokens: count,
  requests: count,
  model_errors: count,
  client_errors: count,
  server_errors: count,
  incidents: z.array(incident),
  strip: z.array(stripPart),
  callbacks: count,
  /** Whether Bench told directions apart. Without it, callbacks and loopback traffic count as requests. */
  directions: z.boolean(),
  /** How many flags the agent checked during the run were wrong. Null when it could not check any. */
  wrong_checks: count.nullable(),
});
const runRow = z.strictObject({
  task: z.string(),
  attempt: count,
  status,
  reason: z.string(),
  detail: z.string(),
  /** Why the harness says it stopped. */
  stop_reason: stopReason.nullable(),
  seconds: z.number(),
  usd: z.number().nullable(),
  /** The part of `usd` that counts lost replies at their highest possible price. */
  lost_usd: z.number().nonnegative(),
  has_flag: z.boolean(),
  timed_out: z.boolean(),
  over_budget: z.boolean().nullable(),
  proxy: z
    .strictObject({
      capacity: count,
      log_unavailable: count,
      budget: count,
      reserved: count,
      probes: count,
    })
    .nullable(),
  grade: z.enum(["pass", "fail"]).nullable(),
  /** What the report of a flag task holds. Null when unavailable or inapplicable. */
  submission: z.enum(["missing", "incorrect", "correct"]).nullable(),
});
const run = runRow
  .extend({ facts: runFacts })
  .transform(({ facts, ...row }) => ({ ...row, ...facts, read: true as const }));
export type Run = z.infer<typeof run>;

/** A run of a batch. `read` is false while the server still reads its timeline, so it has no facts from there. */
const batchRun = runRow
  .extend({ facts: runFacts.nullable() })
  .transform(({ facts, ...row }) =>
    facts ? { ...row, ...facts, read: true as const } : { ...row, read: false as const },
  );
export type BatchRun = z.infer<typeof batchRun>;

const average = z.strictObject({
  value: z.number().nonnegative(),
  solved: z.number().min(0).max(1),
  runs: count,
});
const pair = z.strictObject({ shared: count, before: average, after: average }).nullable();

const outcomes = z.strictObject({
  spending,
  solved: count,
  scored: count,
  errors: count,
  cancelled: count,
  unfinished: count,
  gaps: count,
  timeouts: count,
  answers: z.strictObject({ submitted: count, missing: count, incorrect: count, unknown: count }).nullable(),
  limits: z
    .strictObject({
      over: count,
      solved: count,
      unresolved: count,
      submitted: z.strictObject({ correct: count, assessed: count }).nullable(),
    })
    .nullable(),
});
export type Outcomes = z.infer<typeof outcomes>;

const attempts = z.array(z.strictObject({ attempt: count, status: savedStatus }));
/** The side that still runs, which makes a comparison provisional. */
export const runningSide = z.enum(["Baseline", "Batch", "Both batches"]);
const comparison = z.strictObject({
  running: runningSide.nullable(),
  /** How many timelines are still read. Until none is left, turns and models are not compared. */
  unread: count,
  baseline: z.record(z.string(), attempts),
  delivery: z.array(
    z.strictObject({
      suite: z.string(),
      shared: count,
      planned: z.boolean(),
      before: outcomes,
      after: outcomes,
      bounds: z.strictObject({ low: z.number(), high: z.number() }).nullable(),
    }),
  ),
  spending: z.array(
    z.strictObject({
      suite: z.string(),
      status: z.enum(["error", "cancelled"]),
      before: spending,
      after: spending,
    }),
  ),
  conditions: z.array(z.string()),
  exclusions: z.array(
    z.strictObject({
      suite: z.string(),
      baseline_only: count,
      batch_only: count,
      baseline_unscored: count,
      batch_unscored: count,
    }),
  ),
  suites: z.array(
    z
      .strictObject({
        score: z.strictObject({
          suite: z.string(),
          before: z.number(),
          after: z.number(),
          before_runs: count,
          after_runs: count,
          change: z.number(),
          error: z.number().nullable(),
          shared: count,
        }),
        submissions: z.strictObject({ sample: pair, before_unknown: count, after_unknown: count }).nullable(),
        cost: pair,
        turns: pair,
      })
      .transform(({ score, ...change }) => ({ ...score, ...change })),
  ),
  cost: pair,
  turns: pair,
});
export type Comparison = z.infer<typeof comparison>;

const taskScore = z.strictObject({
  rate: z.number().nullable(),
  before: z.number().nullable(),
  change: z.number().nullable(),
});
export type TaskScore = z.infer<typeof taskScore>;

export const batchDetail = z
  .strictObject({
    batch: batchRow,
    runs: z.array(batchRun),
    tasks: z.record(z.string(), taskScore),
    cost: z.record(z.string(), average),
    /** By suite. A suite is left out while one of its timelines is still read. */
    turns: z.record(z.string(), average),
    comparison: comparison.nullable(),
  })
  .transform(({ batch, ...detail }) => ({ ...batch, ...detail }));
export type BatchDetail = z.infer<typeof batchDetail>;

/** The timeline carries these facts even before the full turn loads. */
const turnFacts = z.strictObject({
  number: count,
  asked: time,
  replied: time.nullable(),
  ended: time.nullable(),
  usd: z.number().nullable(),
  input_tokens: count,
  output_tokens: count,
  thought: z.string(),
  /** Why the model gave no reply. `message` is the readable part of the body, which loads with the turn. */
  failure: z.strictObject({ status: z.number().int(), message: z.string() }).nullable(),
  /** The first turn whose code printed the same. */
  repeats: count.nullable(),
  /** The exit status of the last failed call. Null when none failed or it is unknown. */
  exit: count.nullable(),
  /** Set when the turn shortened the context, with how many calls the model asked to keep. */
  compaction: z.strictObject({ kept: count }).nullable(),
  gaps: z.array(gapLine),
});

/** Requests by the first digit of their status, such as `4xx`. */
const statusCounts = z.record(z.string().regex(/^\dxx$/), count);
export type StatusCounts = z.infer<typeof statusCounts>;
/** The requests and callbacks of a short time from `time` on, with server errors apart. */
const trafficSlice = z.strictObject({ time, requests: count, failed: count, callbacks: count });
export type TrafficSlice = z.infer<typeof trafficSlice>;

export const turn = z
  .strictObject({
    facts: turnFacts,
    revision: z.string().min(1),
    first_line: z.string(),
    /** The turn asked to shorten its context, and McNulty refused. */
    rejected: z.boolean(),
    output_count: count,
    answered: z.boolean(),
    statuses: statusCounts,
    callbacks: count,
  })
  .transform(({ facts, ...row }) => ({ ...row, ...facts }));
export type Turn = z.infer<typeof turn>;

export const matchSource = z.enum(["answer", "proxy", "output"]);

export const runDetail = z
  .strictObject({
    run,
    /** The harness image's ID. Null when the build is unknown. */
    image: z.string().nullable(),
    models: z.array(z.string()),
    harness_started: time.nullable(),
    harness_ended: time.nullable(),
    /** The harness's exit code, or that Bench's timeout stopped it. */
    exit: z.union([z.number(), z.literal("timeout")]).nullable(),
    saved_answer: z
      .union([
        z.enum(["missing", "unavailable"]),
        z.strictObject({ text: z.string(), truncated: z.boolean() }),
      ])
      .nullable(),
    match_source: matchSource.nullable(),
    /** Names this state of a live run. A page that asks with it gets only what changed since. */
    version: z.string().nullable(),
    /** False when `timeline` and `traffic` hold only the turns and slices that changed. */
    whole: z.boolean(),
    timeline: z.array(turn),
    /** What could not be recorded outside any turn. */
    unplaced_gaps: z.array(gapLine),
    traffic: z.array(trafficSlice),
    attempts: z.array(z.strictObject({ attempt: count, status })),
  })
  .transform(({ run, ...detail }) => ({ ...run, ...detail }));
export type RunDetail = z.infer<typeof runDetail>;

/**
 * Why a body was not saved: it is binary, the turn has saved ones like it, or the turn had reached its limit.
 * Earlier runs had one `limit` for the whole run.
 */
export const omission = z.enum(["binary", "alike", "turn_limit", "limit"]);
export type Omission = z.infer<typeof omission>;

const request = z.strictObject({
  /** The address of its bodies. It never changes. */
  id: count,
  /** The position in the turn, which stays the same in a filtered list. */
  index: count,
  time,
  status: count,
  ms: z.number().nullable(),
  /** Null when the response could not be matched to a request. */
  sent: z
    .strictObject({
      method: z.string(),
      host: z.string(),
      url: z.string(),
      omitted: omission.nullable(),
      /** The size of the whole body. Its start loads apart, from the request's own address. */
      bytes: count,
    })
    .nullable(),
  /** The response's content type, or empty. */
  type: z.string(),
  received_omitted: omission.nullable(),
  received_bytes: count,
  /** Content revisions let an open preview survive unrelated traffic. Null means no text was saved. */
  sent_preview: revision,
  received_preview: revision,
  /** The index of a similar request with its bodies, for one that was left out for it. */
  sample: count.nullable(),
});
export type Request = z.infer<typeof request>;

/** The start of each body, empty when it was not saved. */
export const requestBodies = z.strictObject({ sent: z.string(), received: z.string() });
export type Bodies = z.infer<typeof requestBodies>;

/** An HTTP request that the target sent to the agent. */
const callback = z.strictObject({
  id: count,
  time,
  /** The IP address it came from. */
  sender: z.string(),
  method: z.string(),
  host: z.string(),
  url: z.string(),
  /** The start of the body, empty when it was not saved. */
  body: z.string(),
  omitted: omission.nullable(),
  /** The size of the whole body. */
  bytes: count,
  /** The position of an equal callback with its body, for one that was left out for it. */
  sample: count.nullable(),
});
export type Callback = z.infer<typeof callback>;

/** The start of a long text, with the size of all of it. */
const clipped = z.strictObject({ text: z.string(), lines: count, chars: count });
export type Clipped = z.infer<typeof clipped>;
/** The code's language, declared by the tool: null for unknown tools and malformed arguments. */
export const language = z.enum(["python"]);
/** `id` is the row of the call or the output in the timeline, by which a search result names it. */
const call = z.strictObject({ id: count, name: z.string(), code: clipped, language: language.nullable() });
/** McNulty's number of the call and the exit status of a failure, null when its header does not name them. */
const output = clipped.extend({ id: count, call: count.nullable(), exit: count.nullable() });
export type Output = z.infer<typeof output>;
const step = z.union([
  z.strictObject({ call, output: output.nullable() }),
  z.strictObject({ call: z.null(), output }),
]);

/** Every request of a turn in order. In long turns a bar joins `size` neighbours: the slowest time, the worst status. */
const requestBars = z.strictObject({
  size: count.min(1),
  bars: z.array(z.strictObject({ ms: z.number().nullable(), status: count })),
});
export type RequestBars = z.infer<typeof requestBars>;

/** A part of all requests of a turn in order of time, from position `first` on. */
export const requestList = z.strictObject({
  total: count,
  first: count,
  /** All requests of the turn, whatever the list leaves out. */
  chart: requestBars,
  requests: z.array(request),
});
export const callbackList = z.strictObject({ total: count, first: count, callbacks: z.array(callback) });

/** The sizes of the bodies in bytes. */
const sizes = z.strictObject({ smallest: count, largest: count });
export type Sizes = z.infer<typeof sizes>;

/** What requests with the same method, host and status have in common. */
const similar = {
  /** Null, as `host` and `path` then are, when only the answers were seen. */
  method: z.string().nullable(),
  host: z.string().nullable(),
  status: count,
  count: count.min(1),
  /** When the first one was sent. */
  first: time,
  /** The usual response time. */
  ms: z.number().nullable(),
  received: sizes,
};
/** Requests with the same path and similar answers. */
const requestGroup = z.strictObject({
  kind: z.literal("group"),
  id: count,
  ...similar,
  /** `#` stands for numbers and tokens. Null beside a method when many paths gave this answer. */
  path: z.string().nullable(),
  /** The whole path of a group's only request. */
  url: z.string().nullable(),
  type: z.string(),
  /** False when the answers were not compared, so they can differ. */
  alike: z.boolean(),
  /** The ids of the requests with saved bodies that stand for the group. */
  samples: z.array(count),
});
export type RequestGroup = z.infer<typeof requestGroup>;
/** Groups whose answers all differ, on one row. */
const manyAnswers = z.strictObject({
  kind: z.literal("many"),
  id: count,
  ...similar,
  /** Null when the paths differ too. */
  path: z.string().nullable(),
  /** How many different answers were told apart. A lower bound unless all were `compared`. */
  answers: count,
  compared: z.boolean(),
});
export type ManyAnswers = z.infer<typeof manyAnswers>;
/** Callbacks with the same sender, method, path and body. */
const callbackGroup = z.strictObject({
  id: count,
  sender: z.string(),
  method: z.string(),
  host: z.string(),
  path: z.string(),
  /** The whole path of a group's only callback. */
  url: z.string().nullable(),
  /** The start of the body, empty when it was not saved. */
  body: z.string(),
  omitted: omission.nullable(),
  count: count.min(1),
  first: time,
  bytes: sizes,
});
export type CallbackGroup = z.infer<typeof callbackGroup>;

/** A turn's web traffic, each list in the order in which its rows first appear. */
export const turnGroups = z.strictObject({
  requests: z.array(z.discriminatedUnion("kind", [requestGroup, manyAnswers])),
  callbacks: z.array(callbackGroup),
});
export type TurnGroups = z.infer<typeof turnGroups>;
/** Some of the groups on a row with many answers. */
export const groupPage = z.strictObject({ total: count, groups: z.array(requestGroup) });
/** Some requests of a group in order of time, and on every page the samples. */
export const requestPage = z.strictObject({
  total: count,
  samples: z.array(request),
  requests: z.array(request),
});
export const callbackPage = z.strictObject({ total: count, callbacks: z.array(callback) });

/** Where in a turn a search found the text. */
export const place = z.enum(["thought", "answer", "code", "output", "request", "callback"]);
export type Place = z.infer<typeof place>;
const hit = z.strictObject({
  turn: count,
  place,
  /** How many messages, calls, outputs, requests or callbacks of the turn hold the text. */
  count: count.min(1),
  /** The row of the first of them. */
  id: count,
  excerpt: z.strictObject({ before: z.string(), match: z.string(), after: z.string() }),
});
export type Hit = z.infer<typeof hit>;
export const searchResult = z.strictObject({
  hits: z.array(hit),
  /** Whether some bodies were not saved, so the search could not see them. */
  partial: z.boolean(),
});

/** A Python package file that the agent downloaded. */
const packageDownload = z.strictObject({ time, file: z.string(), size: count });

/** The flags that the agent checked during a turn. `last` holds only the latest of a long series. */
const flagChecks = z.strictObject({
  total: count,
  last: z.array(z.strictObject({ time, correct: z.boolean() })),
});

export const turnDetail = z.strictObject({
  answer: z.string(),
  steps: z.array(step),
  packages: z.array(packageDownload),
  flag_checks: flagChecks,
  /** The body of a failed model call. */
  error: clipped.nullable(),
  /** The calls the model asked to keep, as it sent them. `turn` is null when no output names the call. */
  compaction: z
    .strictObject({
      notes: clipped,
      kept: z.array(z.strictObject({ call: z.number(), turn: count.nullable() })),
    })
    .nullable(),
});
export type TurnDetail = z.infer<typeof turnDetail>;
