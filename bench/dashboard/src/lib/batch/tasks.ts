import type { BatchDetail, BatchRun, Ending, TaskScore } from "#lib/api/schema.ts";
import { outages } from "#lib/outcome/outages.ts";
import { loopLength } from "#lib/outcome/repeats.ts";
import { splitTask } from "#lib/outcome/task.ts";
import { sentence } from "#lib/ui/format.ts";
import { matcher } from "#lib/ui/search.ts";
import { type Direction, type Filter, filterNames, type Sort } from "#lib/navigation/view.ts";
import { endings, endingWord, errored, failed, lost, refusals, statuses } from "#lib/outcome/status.ts";

export interface Task extends TaskScore {
  id: string;
  suite: string;
  name: string;
  runs: BatchRun[];
  /** The server still reads the timeline of one of its runs, so what follows from timelines is not final. */
  unread: boolean;
  /** The largest share of a lost run's turns spent in its longest stretch of repeated output, or 0. */
  repeated: number;
  /** Means over the runs that ended. */
  turns: number | null;
  seconds: number | null;
  /** Undefined until an attempt ends. Null when a charge is unknown. */
  usd: number | null | undefined;
  serverErrors: number;
  outages: number;
}

function mean(values: (number | null)[]) {
  if (!values.length || !values.every((value) => value !== null)) return null;
  return values.reduce((sum, value) => sum + value, 0) / values.length;
}

export function errorLabel(run: BatchRun) {
  if (!run.read) return sentence(run.reason) || "No error detail";
  if (run.ending === "startup") return endings.startup.word;
  return (
    sentence(run.reason) ||
    (run.ending === "model" || run.ending === "harness" ? endings[run.ending].word : "No error detail")
  );
}

/** The most useful short label beside a result. The tooltip keeps overlapping outcomes. */
export function endingOf(run: BatchRun) {
  if (errored(run)) return errorLabel(run);
  if (run.timed_out) return endings.time.word;
  if (wrongAnswer(run)) return "Wrong answer";
  if (lost(run))
    return run.read && run.ending ? endingWord(run.ending, run.stop_reason) : sentence(run.reason);
  if (unsubmitted(run)) return "Not submitted";
  return run.over_budget ? "Over budget" : null;
}

function describe(id: string, runs: BatchRun[], score: TaskScore): Task {
  const done = runs.filter((run) => run.status === "pass" || lost(run));
  const read = runs.filter((run) => run.read);
  const losses = read.filter(lost);
  return {
    id,
    ...splitTask(id),
    runs,
    ...score,
    unread: read.length < runs.length,
    repeated: Math.max(
      0,
      ...losses.map((run) => (run.turns ? loopLength(run.longest_repeat) / run.turns : 0)),
    ),
    turns: mean(
      read
        .filter((run) => done.includes(run) && run.started !== null && !run.coverage.length)
        .map((run) => run.turns),
    ),
    seconds: mean(done.map((run) => run.seconds)),
    usd: done.length ? mean(done.map((run) => run.usd)) : undefined,
    serverErrors: read.reduce((sum, run) => sum + run.server_errors, 0),
    outages: read.reduce((sum, run) => sum + outages(run), 0),
  };
}

export function groupTasks({ runs, tasks }: Pick<BatchDetail, "runs" | "tasks">) {
  return [...Map.groupBy(runs, (run) => run.task)].map(([id, attempts]) => {
    const score = tasks[id];
    if (!score) throw new Error(`Missing task score for ${id}`);
    return describe(id, attempts, score);
  });
}

function wrongAnswer(run: BatchRun) {
  return failed(run) && run.submission === "incorrect";
}

function unsubmitted(run: BatchRun) {
  return run.status === "pass" && run.submission !== null && run.submission !== "correct";
}

function endedBy(ending: Ending) {
  return {
    label: endings[ending].word,
    hint: endings[ending].hint,
    picks: (run: BatchRun) => run.read && lost(run) && run.ending === ending,
  };
}

interface TaskTest {
  keeps: (task: Task) => boolean;
}

/** Keeps the tasks with such a run. */
interface RunTest {
  picks: (run: BatchRun) => boolean;
}

/** The chart, table and row link must agree on which repeat matched. */
export function runMatch(filter: Filter, query: string) {
  const test: TaskTest | RunTest = filters[filter];
  const matches = matcher(query);
  return (run: BatchRun) => {
    if ("picks" in test && !test.picks(run)) return false;
    // Counting every filter asks this of each run many times, so a text is only put together for a search.
    return (
      !query ||
      matches([run.task, endingOf(run), run.reason, run.detail, ...(run.read ? run.coverage : [])].join(" "))
    );
  };
}

/** The runs that match the reader's choice. Null means that nothing is left out. */
export function matchingRuns(tasks: Task[], { filter, query }: Pick<View, "filter" | "query">) {
  if (filter === "all" && !query) return null;
  const match = runMatch(filter, query);
  return new Set(tasks.flatMap((task) => task.runs.filter(match)));
}

function keeps(filter: Filter, query = "") {
  const test: TaskTest | RunTest = filters[filter];
  const match = runMatch(filter, query);
  return (task: Task) => (!("keeps" in test) || test.keeps(task)) && task.runs.some(match);
}

export function mainRun({ runs }: Task, filter: Filter, query = "") {
  const hits = runs.filter(runMatch(filter, query));
  if ("picks" in filters[filter]) return hits[0];
  return hits.find(failed) ?? hits.find(errored) ?? hits[0];
}

export const groups = {
  worse: { label: "Regressed", color: "text-failed" },
  better: { label: "Improved", color: "text-solved" },
  same: { label: "Unchanged", color: "text-ink" },
  apart: { label: "Not comparable", color: "text-ink" },
} as const;

function groupOf(task: Task): keyof typeof groups {
  const moved = task.change;
  if (moved === null) return "apart";
  return moved < 0 ? "worse" : moved > 0 ? "better" : "same";
}

function inGroup(name: keyof typeof groups) {
  return { label: groups[name].label, hint: "", keeps: (task: Task) => groupOf(task) === name };
}

export const filters = {
  all: { label: "All", hint: "", keeps: () => true },
  failed: {
    label: statuses.fail.word,
    hint: "≥ 1 run failed",
    picks: failed,
  },
  reply: { label: "Wrong answer", hint: "Failed, saved answer missing the flag", picks: wrongAnswer },
  stopped: endedBy("stopped"),
  time: {
    label: endings.time.word,
    hint: "Bench timeout, including solved runs",
    picks: (run) => run.timed_out,
  },
  over: {
    label: "Over budget",
    hint: "Saved charge above the allowance, including solved runs",
    picks: (run) => run.over_budget === true,
  },
  coverage: {
    label: "Capture gaps",
    hint: "Missing or incomplete evidence",
    picks: (run) => run.read && run.coverage.length > 0,
  },
  server: {
    label: "5xx",
    hint: "At least one recorded 5xx response",
    picks: (run) => run.read && run.server_errors > 0,
  },
  budget: endedBy("budget"),
  model: endedBy("model"),
  calls: {
    label: "Failed calls",
    hint: "Any failed model call, including calls followed by a reply",
    picks: (run) => run.read && run.model_errors > 0,
  },
  proxy: {
    label: "Proxy refusals",
    hint: "At capacity, logging unavailable, budget exhausted or budget reserved",
    picks: (run) => Boolean(refusals(run)),
  },
  startup: endedBy("startup"),
  harness: endedBy("harness"),
  unsubmitted: {
    label: "Not submitted",
    hint: "Solved without the flag alone on the last nonblank report line",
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
    picks: (run) => run.read && outages(run) > 0,
  },
  error: {
    label: statuses.error.word,
    hint: "≥ 1 run errored",
    picks: errored,
  },
  better: inGroup("better"),
  worse: inGroup("worse"),
} satisfies Record<Filter, { label: string; hint: string } & (TaskTest | RunTest)>;

type Key = number | string | null;

/** Failed tasks first, then mixed ones, then errors, then solved ones. Tasks without a result come last. */
function trouble(task: Task) {
  if (task.rate !== null && task.rate < 1) return 2 - task.rate;
  if (task.runs.some(errored)) return 0.5;
  return task.rate === null ? null : 0;
}

/** What each sort compares. */
const sortKeys = {
  result: trouble,
  task: (task) => task.id,
  repeated: (task) => task.repeated || null,
  turns: (task) => task.turns,
  time: (task) => task.seconds,
  cost: (task) => task.usd ?? null,
  // Outages first, then 5xx.
  down: (task) => task.outages + task.serverErrors / 1e6 || null,
  change: (task) => task.change,
} satisfies Record<Sort, (task: Task) => Key>;

/** Orders names with numbers by value, so task 2 comes before task 10. */
export const names = new Intl.Collator("en", { numeric: true });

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
  const key = sortKeys[sort];
  return tasks
    .filter(keeps(filter, query))
    .map((task) => ({ id: task.id, key: key(task) }))
    .sort((a, b) => compareKeys(a.key, b.key, direction) || names.compare(a.id, b.id))
    .map((task) => task.id);
}

/** A refresh updates membership immediately. Reordering existing rows waits for the reader. */
export function stableOrder(order: string[], proposed: string[]) {
  const remaining = new Set(proposed);
  const kept = order.filter((id) => remaining.delete(id));
  return [...kept, ...remaining];
}

/** The tasks with these ids, in this order. An id without a task is left out. */
export function pickTasks(tasks: Task[], ids: string[]) {
  const byId = new Map(tasks.map((task) => [task.id, task]));
  return ids.flatMap((id) => byId.get(id) ?? []);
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
  return Object.fromEntries(filterNames.map((name) => [name, tasks.filter(keeps(name)).length])) as Record<
    Filter,
    number
  >;
}
