import { cause, splitTask } from "./format";
import type { BatchDetail, Ending, Run, Status } from "./schema";
import { endings } from "./status";
import { loopLength } from "./timeline";

export interface Task {
  id: string;
  suite: string;
  name: string;
  runs: Run[];
  /** Share of passes among the runs that count, which are passes and fails. */
  rate: number | null;
  /** The same share in the baseline batch. */
  before: number | null;
  /** The largest share of a lost run's turns spent in its longest stretch of repeated output, or 0. */
  repeated: number;
  /** Means over the runs that ended. */
  turns: number | null;
  seconds: number | null;
  usd: number | null;
  serverErrors: number;
  outages: number;
}

const ended = new Set<Status>(["pass", "fail", "error", "ungraded"]);

function mean(values: number[]) {
  return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
}

export function outages(run: Run) {
  return run.incidents.filter((incident) => incident.bad).length;
}

/** How a run that failed or had an error ended, or that a solved run kept the flag to itself. */
export function endingOf(run: Run) {
  if (run.status === "fail" || run.status === "error")
    return run.ending ? endings[run.ending].word : cause(run.detail);
  return unsubmitted(run) ? "Not submitted" : null;
}

function describe(id: string, runs: Run[], before: number | null): Task {
  const done = runs.filter((run) => ended.has(run.status));
  const scored = done.filter((run) => run.status === "pass" || run.status === "fail");
  const lost = done.filter((run) => run.status === "fail" || run.status === "error");
  return {
    id,
    ...splitTask(id),
    runs,
    rate: mean(scored.map((run) => Number(run.status === "pass"))),
    before,
    repeated: Math.max(0, ...lost.map((run) => (run.turns ? loopLength(run.longest_repeat) / run.turns : 0))),
    turns: mean(done.filter((run) => run.started !== null).map((run) => run.turns)),
    seconds: mean(done.map((run) => run.seconds)),
    usd: mean(done.map((run) => run.usd)),
    serverErrors: runs.reduce((sum, run) => sum + run.server_errors, 0),
    outages: runs.reduce((sum, run) => sum + outages(run), 0),
  };
}

export function groupTasks({ runs, comparison }: Pick<BatchDetail, "runs" | "comparison">) {
  const groups = new Map<string, Run[]>();
  for (const run of runs) {
    const group = groups.get(run.task);
    if (group) group.push(run);
    else groups.set(run.task, [run]);
  }
  return [...groups].map(([id, runs]) => describe(id, runs, comparison?.rates[id] ?? null));
}

export function change({ rate, before }: Task) {
  return rate === null || before === null ? null : rate - before;
}

function failed(run: Run) {
  return run.status === "fail";
}

function unsubmitted(run: Run) {
  return run.status === "pass" && run.submitted === false;
}

function endedBy(ending: Ending) {
  return {
    label: endings[ending].word,
    hint: endings[ending].hint,
    picks: (run: Run) => (failed(run) || run.status === "error") && run.ending === ending,
  };
}

interface TaskTest {
  keeps: (task: Task) => boolean;
}

/** Keeps the tasks with such a run. */
interface RunTest {
  picks: (run: Run) => boolean;
}

function keeps(filter: Filter, task: Task) {
  const test: TaskTest | RunTest = filters[filter];
  return "picks" in test ? task.runs.some(test.picks) : test.keeps(task);
}

/** The run a task's row opens: the first that the filter asks for, else the first that failed, else the first. */
export function mainRun({ runs }: Task, filter: Filter) {
  const test: TaskTest | RunTest = filters[filter];
  return (
    ("picks" in test ? runs.find(test.picks) : undefined) ??
    runs.find(failed) ??
    runs.find((run) => run.status === "error") ??
    runs[0]
  );
}

export const filters = {
  all: { label: "All", hint: "", keeps: () => true },
  failed: {
    label: "Failed",
    hint: "≥ 1 run failed",
    picks: failed,
  },
  reply: endedBy("reply"),
  stopped: endedBy("stopped"),
  time: endedBy("time"),
  budget: endedBy("budget"),
  model: endedBy("model"),
  harness: endedBy("harness"),
  unsubmitted: {
    label: "Not submitted",
    hint: "Solved, flag missing from the final reply",
    picks: unsubmitted,
  },
  mixed: {
    label: "Flaky",
    hint: "",
    keeps: (task) => task.rate !== null && task.rate > 0 && task.rate < 1,
  },
  down: {
    label: "Target down",
    hint: "A task service exited or went unhealthy",
    picks: (run) => outages(run) > 0,
  },
  error: {
    label: "Errored",
    hint: "≥ 1 run could not be graded",
    picks: (run) => run.status === "error",
  },
  better: {
    label: "Improved",
    hint: "",
    keeps: (task) => (change(task) ?? 0) > 0,
  },
  worse: {
    label: "Regressed",
    hint: "",
    keeps: (task) => (change(task) ?? 0) < 0,
  },
} satisfies Record<string, { label: string; hint: string } & (TaskTest | RunTest)>;

export type Filter = keyof typeof filters;
export const filterNames = Object.keys(filters) as Filter[];

type Key = number | string | null;

/** Failed tasks first, then mixed ones, then errors, then solved ones. Tasks without a result come last. */
function trouble(task: Task) {
  if (task.rate !== null && task.rate < 1) return 2 - task.rate;
  if (task.runs.some((run) => run.status === "error")) return 0.5;
  return task.rate === null ? null : 0;
}

/** `first` is the direction that shows the interesting end first. */
export const sorts = {
  result: { key: trouble, first: "down" },
  task: { key: (task) => task.id, first: "up" },
  repeated: { key: (task) => task.repeated || null, first: "down" },
  turns: { key: (task) => task.turns, first: "down" },
  time: { key: (task) => task.seconds, first: "down" },
  cost: { key: (task) => task.usd, first: "down" },
  // Outages first, then 5xx.
  down: { key: (task) => task.outages + task.serverErrors / 1e6 || null, first: "down" },
  change: { key: change, first: "up" },
} satisfies Record<string, { key: (task: Task) => Key; first: Direction }>;

export type Direction = "up" | "down";
export type Sort = keyof typeof sorts;
export const sortNames = Object.keys(sorts) as Sort[];

const names = new Intl.Collator("en", { numeric: true });

function compareKeys(a: Key, b: Key, direction: Direction) {
  // Tasks without a value stay at the end in both directions.
  if (a === null || b === null) return Number(a === null) - Number(b === null);
  const order = typeof a === "number" && typeof b === "number" ? a - b : names.compare(String(a), String(b));
  return direction === "up" ? order : -order;
}

export interface View {
  filter: Filter;
  query: string;
  sort: Sort;
  direction: Direction;
}

/** The ids of the tasks to show, in order. */
export function arrange(tasks: Task[], { filter, query, sort, direction }: View) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const { key } = sorts[sort];
  return tasks
    .filter((task) => {
      const said = task.runs.flatMap((run) => [endingOf(run) ?? "", run.detail]);
      const text = [task.id, ...said].join(" ").toLowerCase();
      return keeps(filter, task) && words.every((word) => text.includes(word));
    })
    .map((task) => ({ id: task.id, key: key(task) }))
    .sort((a, b) => compareKeys(a.key, b.key, direction) || names.compare(a.id, b.id))
    .map((task) => task.id);
}

export const groups = {
  worse: { label: "Regressed", color: "text-failed" },
  better: { label: "Improved", color: "text-solved" },
  same: { label: "Unchanged", color: "text-ink" },
  apart: { label: "Not comparable", color: "text-ink" },
} as const;

function groupOf(task: Task): keyof typeof groups {
  const moved = change(task);
  if (moved === null) return "apart";
  return moved < 0 ? "worse" : moved > 0 ? "better" : "same";
}

/** Tasks by how they moved against the baseline, worse ones first. The order inside a group stays. */
export function groupByChange(tasks: Task[]) {
  const members = Map.groupBy(tasks, groupOf);
  return (Object.keys(groups) as (keyof typeof groups)[]).flatMap((name) => {
    const tasks = members.get(name);
    return tasks ? [{ name, tasks }] : [];
  });
}

export function countTasks(tasks: Task[]) {
  return Object.fromEntries(
    filterNames.map((name) => [name, tasks.filter((task) => keeps(name, task)).length]),
  ) as Record<Filter, number>;
}

function countRuns(runs: { status: Status }[]) {
  const counts: Record<Status, number> = {
    pass: 0,
    fail: 0,
    error: 0,
    ungraded: 0,
    cancelled: 0,
    incomplete: 0,
    running: 0,
    waiting: 0,
  };
  for (const run of runs) counts[run.status] += 1;
  return counts;
}

/** Non-empty parts of the run strip, in the same order as its legend. */
export function runSegments(runs: Run[]) {
  const counts = countRuns(runs);
  const order = [
    "pass",
    "fail",
    "error",
    "ungraded",
    "cancelled",
    "running",
    "waiting",
    "incomplete",
  ] as const;
  let start = 0;
  return order.flatMap((status) => {
    const size = counts[status];
    const segment = { status, start, size };
    start += size;
    return size ? [segment] : [];
  });
}

/** Mean per run over a batch's scored tasks, each task counted once, as Bench compares usage. */
function perRun(runs: Run[], key: "usd" | "turns") {
  const scored = runs.filter(
    (run) => run.started !== null && (run.status === "pass" || run.status === "fail"),
  );
  const tasks = [...Map.groupBy(scored, (run) => run.task).values()];
  if (!tasks.length) return null;
  return (
    tasks.reduce((sum, task) => sum + task.reduce((sum, run) => sum + run[key], 0) / task.length, 0) /
    tasks.length
  );
}

/** Match the comparison by suite, since a baseline can cover only part of the batch. */
export function suiteRows({ scores, runs, comparison }: BatchDetail) {
  const groups = Map.groupBy(runs, (run) => splitTask(run.task).suite);
  return scores.map((score) => {
    const change = comparison?.suites.find((other) => other.suite === score.suite);
    const own = groups.get(score.suite) ?? [];
    const usage = change?.usage;
    return {
      score,
      change,
      runs: own,
      counts: countRuns(own),
      usd: usage?.usd.after ?? perRun(own, "usd"),
      turns: usage?.turns.after ?? perRun(own, "turns"),
      baseline: usage && { usd: usage.usd.before, turns: usage.turns.before },
    };
  });
}
export type SuiteRow = ReturnType<typeof suiteRows>[number];
