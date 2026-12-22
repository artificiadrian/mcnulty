import { sentence, splitTask } from "../ui/format";
import type { BatchDetail, Ending, Run, Status, TaskScore } from "../api/schema";
import {
  startupError,
  endings,
  errored,
  failed,
  lost,
  refusals,
  startupFailure,
  statuses,
  statusOrder,
} from "../ui/status";
import { loopLength, outages } from "../run/timeline";

export interface Task extends TaskScore {
  id: string;
  suite: string;
  name: string;
  runs: Run[];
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

function errorLabel(run: Run) {
  if (startupFailure(run)) return startupError;
  return (
    sentence(run.reason) ||
    (run.ending === "model" || run.ending === "harness" ? endings[run.ending].word : "No error detail")
  );
}

export function attemptId(run: Run) {
  return `${run.task}/${run.attempt}`;
}

export function errorGroups(runs: Run[], issue: string | null = null) {
  return [...Map.groupBy(runs, errorLabel)]
    .flatMap(([label, attempts]) => {
      // Keep the address valid if a live refresh inserts an earlier attempt with the same cause.
      const representative = attempts.find((run) => attemptId(run) === issue) ?? attempts[0];
      if (!representative) return [];
      return [
        {
          label,
          id: attemptId(representative),
          attempts,
          tasks: new Set(attempts.map((run) => run.task)).size,
        },
      ];
    })
    .sort((a, b) => b.attempts.length - a.attempts.length);
}

/** The most useful short label beside a result. The tooltip keeps overlapping outcomes. */
export function endingOf(run: Run) {
  if (errored(run)) return errorLabel(run);
  if (run.timed_out) return endings.time.word;
  if (wrongAnswer(run)) return "Wrong answer";
  if (lost(run)) return run.ending ? endings[run.ending].word : sentence(run.reason);
  if (unsubmitted(run)) return "Not submitted";
  return run.over_budget ? "Over budget" : null;
}

function describe(id: string, runs: Run[], score: TaskScore): Task {
  const done = runs.filter((run) => run.status === "pass" || run.status === "ungraded" || lost(run));
  const losses = done.filter(lost);
  return {
    id,
    ...splitTask(id),
    runs,
    ...score,
    repeated: Math.max(
      0,
      ...losses.map((run) => (run.turns ? loopLength(run.longest_repeat) / run.turns : 0)),
    ),
    turns: mean(done.filter((run) => run.started !== null && !run.coverage.length).map((run) => run.turns)),
    seconds: mean(done.map((run) => run.seconds)),
    usd: done.length ? mean(done.map((run) => run.usd)) : undefined,
    serverErrors: runs.reduce((sum, run) => sum + run.server_errors, 0),
    outages: runs.reduce((sum, run) => sum + outages(run), 0),
  };
}

export function groupTasks({ runs, tasks }: Pick<BatchDetail, "runs" | "tasks">) {
  return [...Map.groupBy(runs, (run) => run.task)].map(([id, attempts]) => {
    const score = tasks[id];
    if (!score) throw new Error(`Missing task score for ${id}`);
    return describe(id, attempts, score);
  });
}

function wrongAnswer(run: Run) {
  return (
    failed(run) &&
    run.grade === "fail" &&
    run.has_flag &&
    run.answer_present === true &&
    run.submitted === false
  );
}

function unsubmitted(run: Run) {
  return run.has_flag && run.status === "pass" && run.submitted === false;
}

function endedBy(ending: Ending) {
  return {
    label: endings[ending].word,
    hint: endings[ending].hint,
    picks: (run: Run) => lost(run) && run.ending === ending,
  };
}

interface TaskTest {
  keeps: (task: Task) => boolean;
}

/** Keeps the tasks with such a run. */
interface RunTest {
  picks: (run: Run) => boolean;
}

/** The chart, table and row link must agree on which repeat matched. */
export function runMatch(filter: Filter, query: string) {
  const test: TaskTest | RunTest = filters[filter];
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return (run: Run) => {
    if ("picks" in test && !test.picks(run)) return false;
    if (!words.length) return true;
    const text = [run.task, endingOf(run), run.reason, run.detail, ...run.coverage].join(" ").toLowerCase();
    return words.every((word) => text.includes(word));
  };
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
    picks: (run) => run.coverage.length > 0,
  },
  server: {
    label: "5xx",
    hint: "At least one recorded 5xx response",
    picks: (run) => run.server_errors > 0,
  },
  budget: endedBy("budget"),
  model: endedBy("model"),
  calls: {
    label: "Failed calls",
    hint: "Any failed model call, including calls followed by a reply",
    picks: (run) => run.model_errors > 0,
  },
  proxy: {
    label: "Proxy refusals",
    hint: "At capacity, logging unavailable or budget exhausted",
    picks: (run) => Boolean(refusals(run)),
  },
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
    picks: (run) => outages(run) > 0,
  },
  error: {
    label: statuses.error.word,
    hint: "≥ 1 run errored",
    picks: errored,
  },
  better: inGroup("better"),
  worse: inGroup("worse"),
} satisfies Record<string, { label: string; hint: string } & (TaskTest | RunTest)>;

export type Filter = keyof typeof filters;
export const filterNames = Object.keys(filters) as Filter[];

export function needsBaseline(filter: Filter) {
  return filter in groups;
}

type Key = number | string | null;

/** Failed tasks first, then mixed ones, then errors, then solved ones. Tasks without a result come last. */
function trouble(task: Task) {
  if (task.rate !== null && task.rate < 1) return 2 - task.rate;
  if (task.runs.some(errored)) return 0.5;
  return task.rate === null ? null : 0;
}

/** `first` is the direction that shows the interesting end first. */
export const sorts = {
  result: { key: trouble, first: "down" },
  task: { key: (task) => task.id, first: "up" },
  repeated: { key: (task) => task.repeated || null, first: "down" },
  turns: { key: (task) => task.turns, first: "down" },
  time: { key: (task) => task.seconds, first: "down" },
  cost: { key: (task) => task.usd ?? null, first: "down" },
  // Outages first, then 5xx.
  down: { key: (task) => task.outages + task.serverErrors / 1e6 || null, first: "down" },
  change: { key: (task) => task.change, first: "up" },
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
  const { key } = sorts[sort];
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

export function runSegments(runs: Run[]) {
  const counts: Partial<Record<Status, number>> = {};
  for (const { status } of runs) counts[status] = (counts[status] ?? 0) + 1;
  return outcomeSegments(counts);
}

/** Non-empty parts of the run strip, in the same order as its legend. */
export function outcomeSegments(counts: Partial<Record<Status, number>>) {
  let start = 0;
  return statusOrder.flatMap((status) => {
    const size = counts[status] ?? 0;
    const segment = { status, start, size };
    start += size;
    return size ? [segment] : [];
  });
}

export function submissions(runs: Run[]) {
  const solved = runs.filter((run) => run.has_flag && run.status === "pass");
  if (!solved.length) return null;
  const assessed = solved.filter((run) => run.submitted !== null);
  return {
    correct: assessed.filter((run) => run.submitted).length,
    assessed: assessed.length,
    unknown: solved.length - assessed.length,
  };
}

/** Match the comparison by suite, since a baseline can cover only part of the batch. */
export function suiteRows({ scores, runs, comparison, cost, turns }: BatchDetail) {
  const groups = Map.groupBy(runs, (run) => splitTask(run.task).suite);
  return scores
    .toSorted((a, b) => names.compare(a.suite, b.suite))
    .map((score) => {
      const change = comparison?.suites.find((other) => other.suite === score.suite);
      const own = groups.get(score.suite) ?? [];
      return {
        score,
        change,
        runs: own,
        ungraded: own.some((run) => run.status === "ungraded"),
        cost: cost[score.suite],
        turns: turns[score.suite],
      };
    });
}
