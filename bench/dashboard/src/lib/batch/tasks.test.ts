import { describe, expect, test } from "vitest";
import { gradeNote, submission } from "../ui/status";
import type { Run, Status } from "../api/schema";
import {
  arrange,
  countTasks,
  endingOf,
  errorGroups,
  groupByChange,
  groupTasks,
  mainRun,
  runMatch,
  runSegments,
  stableOrder,
  submissions,
  suiteRows,
} from "./tasks";

function makeRun(task: string, attempt: number, status: Status, facts: Partial<Run> = {}): Run {
  return {
    task,
    attempt,
    status,
    reason: "",
    detail: "",
    seconds: 10,
    usd: 0.1,
    lost_usd: 0,
    has_flag: true,
    started: 0,
    observation: null,
    grade: null,
    answer_present: null,
    submitted: null,
    ending: null,
    repeated: 0,
    longest_repeat: null,
    turns: 4,
    spent: 0.1,
    input_tokens: 0,
    output_tokens: 0,
    requests: 0,
    proxy: null,
    model_errors: 0,
    client_errors: 0,
    server_errors: 0,
    incidents: [],
    coverage: [],
    timed_out: false,
    over_budget: false,
    strip: [],
    ...facts,
  };
}

test("the saved answer determines submission independently of model replies and flag observations", () => {
  const run = makeRun("s/test", 1, "fail", { grade: "fail", ending: "reply" });
  expect(endingOf(run)).toBe("Model reply");
  expect(submission(run)).toBe("Submission unknown");
  const missing = { ...run, submitted: false, answer_present: false };
  expect(endingOf(missing)).toBe("Model reply");
  expect(submission(missing)).toBe("Not submitted · No report");
  const wrong = { ...missing, answer_present: true };
  expect(submission(wrong)).toBe("Not submitted");
  expect(endingOf(wrong)).toBe("Wrong answer");
  expect(submission({ ...wrong, submitted: true })).toBe("Submitted");
  expect(submission({ ...wrong, has_flag: false })).toBeNull();
  const error = makeRun("s/test", 1, "error", { grade: "pass", submitted: false });
  expect(gradeNote(error)).toBe("Grade solved · excluded from score");
  expect(submission(error)).toBe("Not submitted");
});

test("submission coverage counts assessed, eligible flag solves only", () => {
  const pass = makeRun("s/test", 1, "pass", { submitted: true });
  const excluded = [
    { ...pass, has_flag: false },
    makeRun("s/test", 2, "error", { grade: "pass", submitted: true }),
    makeRun("s/test", 3, "fail", { submitted: false }),
  ];
  expect(submissions(excluded)).toBeNull();
  expect(submissions([{ ...pass, submitted: null }])).toEqual({ correct: 0, assessed: 0, unknown: 1 });
  const solved = [pass, { ...pass, submitted: null }, { ...pass, submitted: false }];
  expect(submissions([...excluded, ...solved])).toEqual({ correct: 1, assessed: 2, unknown: 1 });
});

const down = { time: 0, service: "web", text: "is unhealthy", bad: true, turn: 1 };

const runs = [
  makeRun("s/solved", 1, "pass", { submitted: false }),
  makeRun("s/failed", 1, "fail", {
    reason: "timed out",
    detail: "no answer submitted",
    turns: 10,
    ending: "time",
    timed_out: true,
    longest_repeat: { first: 2, last: 9 },
  }),
  makeRun("s/mixed", 1, "pass"),
  makeRun("s/error", 1, "error", { reason: "harness exited with code 1", detail: "no answer submitted" }),
  makeRun("s/waiting", 1, "waiting"),
  makeRun("s/solved", 2, "pass"),
  makeRun("s/failed", 2, "fail", {
    reason: "timed out",
    detail: "answer is wrong",
    turns: 20,
    ending: "time",
    timed_out: true,
    incidents: [down],
  }),
  makeRun("s/mixed", 2, "fail", {
    reason: "answer is wrong",
    ending: "reply",
    grade: "fail",
    submitted: false,
    answer_present: true,
  }),
];
const tasks = groupTasks({
  runs,
  tasks: {
    "s/solved": { rate: 1, before: 0.5, change: 0.5 },
    "s/mixed": { rate: 0.5, before: 1, change: -0.5 },
    "s/failed": { rate: 0, before: 0, change: 0 },
    "s/error": { rate: null, before: null, change: null },
    "s/waiting": { rate: null, before: null, change: null },
  },
});
const start = { filter: "all", query: "", sort: "result", direction: "down" } as const;

function find(name: string) {
  const task = tasks.find((task) => task.name === name);
  if (!task) throw new Error(name);
  return task;
}

describe("groupTasks", () => {
  test("uses the rates supplied by Bench", () => {
    expect(find("mixed").rate).toBe(0.5);
    expect(find("error").rate).toBeNull();
    expect(find("waiting").rate).toBeNull();
  });

  test("shows the facts of an ungraded run without scoring it, and no facts of a cancelled one", () => {
    const [ungraded, cancelled] = groupTasks({
      runs: [makeRun("s/open", 1, "ungraded"), makeRun("s/stopped", 1, "cancelled")],
      tasks: {
        "s/open": { rate: null, before: null, change: null },
        "s/stopped": { rate: null, before: null, change: null },
      },
    });
    expect(ungraded).toMatchObject({ rate: null, turns: 4 });
    expect(cancelled).toMatchObject({ rate: null, turns: null });
    expect([ungraded, cancelled].map((task) => task?.runs.map(endingOf))).toEqual([[null], [null]]);
  });

  test("partial timelines keep their costs but do not lower mean turns", () => {
    const [task] = groupTasks({
      runs: [
        makeRun("s/a", 1, "pass", { usd: 1 }),
        makeRun("s/a", 2, "pass", { usd: 3, turns: 1, coverage: ["Timeline incomplete"] }),
      ],
      tasks: { "s/a": { rate: 1, before: null, change: null } },
    });
    expect(task).toMatchObject({ turns: 4, usd: 2 });
  });

  test("takes the ending of a run without a timeline from its detail", () => {
    const old = makeRun("s/old", 1, "fail", {
      started: null,
      reason: "answer is wrong",
      detail: "web stopped",
    });
    expect(endingOf(old)).toBe("Answer is wrong");
  });

  test("names how each attempt ended", () => {
    expect(find("failed").runs.map(endingOf)).toEqual(["Out of time", "Out of time"]);
    expect(endingOf(makeRun("s/quiet", 1, "pass", { submitted: false }))).toBe("Not submitted");
    expect(endingOf(makeRun("s/won", 1, "pass"))).toBeNull();
  });

  test("takes the largest share of turns a failed run spent repeating", () => {
    expect([find("failed").repeated, find("solved").repeated]).toEqual([0.8, 0]);
  });

  test("averages the runs that ended", () => {
    expect(find("failed").turns).toBe(15);
    expect(find("waiting").turns).toBeNull();
  });

  test("an unknown charge keeps the mean cost unknown", () => {
    const [task] = groupTasks({
      runs: [makeRun("s/a", 1, "pass"), makeRun("s/a", 2, "error", { usd: null })],
      tasks: { "s/a": { rate: 1, before: null, change: null } },
    });
    expect(task?.usd).toBeNull();
  });

  test("compares with the baseline only where both have a score", () => {
    expect(find("solved").change).toBe(0.5);
    expect(find("mixed").change).toBe(-0.5);
    expect(find("error").change).toBeNull();
  });
});

describe("arrange", () => {
  test("puts failed tasks first and tasks without a result last", () => {
    expect(arrange(tasks, start)).toEqual(["s/failed", "s/mixed", "s/error", "s/solved", "s/waiting"]);
  });

  test("keeps tasks without a value last in both directions", () => {
    const up = arrange(tasks, { ...start, sort: "turns", direction: "up" });
    const down = arrange(tasks, { ...start, sort: "turns", direction: "down" });
    expect([up[0], up.at(-1)]).toEqual(["s/error", "s/waiting"]);
    expect([down[0], down.at(-1)]).toEqual(["s/failed", "s/waiting"]);
  });

  test("finds words in the name and in the full reason", () => {
    expect(arrange(tasks, { ...start, query: "WRONG mix" })).toEqual(["s/mixed"]);
    expect(arrange(tasks, { ...start, query: "no answer" })).toEqual(["s/failed", "s/error"]);
    expect(arrange(tasks, { ...start, query: "no answer", filter: "failed" })).toEqual(["s/failed"]);
  });

  test("filters", () => {
    expect(arrange(tasks, { ...start, filter: "failed" })).toEqual(["s/failed", "s/mixed"]);
    expect(arrange(tasks, { ...start, filter: "error" })).toEqual(["s/error"]);
    expect(arrange(tasks, { ...start, filter: "time" })).toEqual(["s/failed"]);
    expect(arrange(tasks, { ...start, filter: "unsubmitted" })).toEqual(["s/solved"]);
    expect(arrange(tasks, { ...start, filter: "better" })).toEqual(["s/solved"]);
    expect(arrange(tasks, { ...start, filter: "worse" })).toEqual(["s/mixed"]);
  });
});

test("an errored run contributes to its ending and repeated output", () => {
  const run = makeRun("s/error", 1, "error", {
    ending: "model",
    turns: 10,
    longest_repeat: { first: 2, last: 6 },
  });
  const tasks = groupTasks({
    runs: [run],
    tasks: { "s/error": { rate: null, before: null, change: null } },
  });
  expect(endingOf(run)).toBe("Model error");
  expect(tasks[0]?.repeated).toBe(0.5);
  expect(arrange(tasks, { ...start, filter: "model" })).toEqual(["s/error"]);
});

test("a harness exit with no model call reads as a startup error, apart from an agent-time crash", () => {
  const reason = "harness exited with code 1";
  const startup = makeRun("s/boot", 1, "error", { ending: "harness", requests: 0, turns: 0, reason });
  const crash = makeRun("s/crash", 1, "error", { ending: "harness", requests: 0, turns: 3, reason });
  expect(endingOf(startup)).toBe("Startup error");
  expect(endingOf(crash)).toBe("Harness exited with code 1");
  const labels = errorGroups([startup, crash])
    .map((group) => group.label)
    .sort();
  expect(labels).toEqual(["Harness exited with code 1", "Startup error"]);
});

test("a row opens the run its filter asks for, else the first that failed", () => {
  expect(mainRun(find("mixed"), "all")?.attempt).toBe(2);
  expect(mainRun(find("failed"), "down")?.attempt).toBe(2);
  expect(mainRun(find("solved"), "unsubmitted")?.attempt).toBe(1);
});

test("errors group by cause and search opens the repeat with that error", () => {
  const runs = [
    makeRun("s/test", 1, "error", { reason: "setup failed", detail: "image missing" }),
    makeRun("s/test", 2, "error", { reason: "setup failed", detail: "service missing" }),
    makeRun("s/other", 1, "error"),
  ];
  expect(errorGroups(runs)).toEqual([
    { label: "Setup failed", id: "s/test/1", attempts: runs.slice(0, 2), tasks: 1 },
    { label: "No error detail", id: "s/other/1", attempts: runs.slice(2), tasks: 1 },
  ]);
  const task = { ...find("error"), runs: runs.slice(0, 2) };
  expect(mainRun(task, "error", "service missing")?.attempt).toBe(2);
  expect(runs.filter(runMatch("error", "service missing"))).toEqual([runs[1]]);
  expect(arrange([task], { ...start, filter: "error", query: "image service" })).toEqual([]);
});

test("saved timeouts and charges include passes without timelines, independent of budget stops", () => {
  const task = {
    ...find("solved"),
    runs: [
      makeRun("s/solved", 1, "fail", { ending: "budget" }),
      makeRun("s/solved", 2, "pass", { timed_out: true, coverage: ["Timeline missing"] }),
      makeRun("s/solved", 3, "pass", { timed_out: true, over_budget: true }),
      makeRun("s/solved", 4, "error", { over_budget: true, server_errors: 1 }),
    ],
  };
  expect(countTasks([task])).toMatchObject({ time: 1, budget: 1, over: 1, coverage: 1, server: 1 });
  expect(mainRun(task, "time")?.attempt).toBe(2);
  expect(mainRun(task, "over")?.attempt).toBe(3);
  expect(mainRun(task, "server")?.attempt).toBe(4);
  expect(mainRun(task, "budget")?.attempt).toBe(1);
});

test("failed calls and proxy refusals remain visible after a successful reply", () => {
  const recovered = makeRun("s/solved", 2, "pass", {
    ending: "reply",
    model_errors: 2,
    proxy: { capacity: 1, log_unavailable: 0, budget: 0, probes: 0 },
  });
  const task = { ...find("solved"), runs: [makeRun("s/solved", 1, "pass"), recovered] };
  expect(countTasks([task])).toMatchObject({ model: 0, calls: 1, proxy: 1, error: 0 });
  expect(mainRun(task, "calls")).toBe(recovered);
  expect(mainRun(task, "proxy")).toBe(recovered);
});

test("groupByChange puts tasks that got worse first", () => {
  const names = groupByChange(tasks).map(({ name, tasks }) => [name, tasks.map((task) => task.name)]);
  expect(names).toEqual([
    ["worse", ["mixed"]],
    ["better", ["solved"]],
    ["same", ["failed"]],
    ["apart", ["error", "waiting"]],
  ]);
});

test("countTasks counts each filter", () => {
  expect(countTasks(tasks)).toEqual({
    all: 5,
    failed: 2,
    reply: 1,
    stopped: 0,
    time: 1,
    over: 0,
    coverage: 0,
    server: 0,
    budget: 0,
    model: 0,
    calls: 0,
    proxy: 0,
    harness: 0,
    unsubmitted: 1,
    mixed: 1,
    down: 1,
    error: 1,
    better: 1,
    worse: 1,
  });
});

describe("suiteRows", () => {
  const score = (suite: string) => ({ suite, solved: 0.5, error: null, tasks: 2, scored: 2 });
  const cost = {
    shared: 2,
    before: { value: 0.3, solved: 0.4, runs: 2 },
    after: { value: 0.2, solved: 0.5, runs: 3 },
  };
  const turns = {
    shared: 1,
    before: { value: 9, solved: 1, runs: 1 },
    after: { value: 8, solved: 0, runs: 1 },
  };
  const batch = {
    name: "b",
    state: "completed" as const,
    settings: null,
    scores: [score("x"), score("y")],
    tasks: {},
    cost: { x: { value: 3.5, solved: 0.5, runs: 3 } },
    turns: { x: { value: 4.5, solved: 0.5, runs: 3 } },
    runs: [
      makeRun("x/a", 1, "pass", { usd: 1, turns: 2 }),
      makeRun("x/a", 2, "fail", { usd: 3, turns: 4 }),
      makeRun("x/b", 1, "pass", { usd: 5, turns: 6 }),
      makeRun("x/c", 1, "error", { usd: 100 }),
      makeRun("y/a", 1, "ungraded", { started: null }),
    ],
    comparison: {
      running: null,
      baseline: {},
      suites: [
        {
          suite: "x",
          before: 0.4,
          after: 0.5,
          before_runs: 2,
          after_runs: 3,
          change: 0.1,
          error: 0.05,
          shared: 2,
          cost,
          turns,
          submissions: null,
        },
      ],
      exclusions: [],
      conditions: [],
      cost,
      turns,
      spending: [],
      delivery: [],
    },
  };

  test("suite headings follow the comparison table even when the plan has another order", () => {
    const rows = suiteRows({ ...batch, scores: [score("y"), score("x")] });
    expect(rows.map((row) => row.score.suite)).toEqual(["x", "y"]);
  });

  test("a suite with tasks in both compares over them", () => {
    const [x] = suiteRows(batch);
    expect(x).toMatchObject({
      score: { suite: "x" },
      cost: batch.cost.x,
      turns: batch.turns.x,
      change: { cost, turns },
    });
    expect(x?.ungraded).toBe(false);
  });

  test("without a baseline, each task's runs count once and unscored runs not at all", () => {
    const [x, y] = suiteRows({ ...batch, comparison: null });
    expect(x).toMatchObject({ cost: { value: (2 + 5) / 2 }, turns: { value: (3 + 6) / 2 } });
    expect(y).toMatchObject({
      score: { suite: "y" },
      cost: undefined,
      turns: undefined,
      change: undefined,
      ungraded: true,
    });
  });

  test("only suites scored in both batches have a change", () => {
    const [x, y] = suiteRows(batch);
    expect(x?.change?.shared).toBe(2);
    expect(y?.change).toBeUndefined();
  });
});

test("the strip counts attempts across suites and omits empty statuses", () => {
  expect(runSegments([])).toEqual([]);
  expect(runSegments([...runs, makeRun("other/task", 1, "running")])).toEqual([
    { status: "pass", start: 0, size: 3 },
    { status: "fail", start: 3, size: 3 },
    { status: "error", start: 6, size: 1 },
    { status: "running", start: 7, size: 1 },
    { status: "waiting", start: 8, size: 1 },
  ]);
});

test("the strip keeps the legend order even when every status occurs", () => {
  const order: Status[] = [
    "pass",
    "fail",
    "error",
    "ungraded",
    "cancelled",
    "running",
    "waiting",
    "incomplete",
  ];
  const segments = runSegments(order.map((status, i) => makeRun("s/task", i + 1, status)).reverse());
  expect(segments.map(({ status }) => status)).toEqual(order);
});

test("repeated bad events count once until their service recovers", () => {
  const incidents = [down, { ...down, time: 1 }, { ...down, time: 2, bad: false }, { ...down, time: 3 }];
  const [task] = groupTasks({
    runs: [makeRun("s/a", 1, "fail", { incidents })],
    tasks: { "s/a": { rate: 0, before: null, change: null } },
  });
  expect(task?.outages).toBe(2);
  expect(task?.runs[0]?.incidents).toHaveLength(4);
});

test("selecting an error group never uses substring search", () => {
  const runs = [10, 1].map((code, index) =>
    makeRun("s/test", index + 1, "error", { reason: `harness exited with code ${code}` }),
  );
  const group = errorGroups(runs).find((group) => group.label === "Harness exited with code 1");
  expect(group?.attempts).toEqual([runs[1]]);
});

test("an error link still selects its cause after an earlier attempt joins it", () => {
  const runs = [1, 2].map((attempt) => makeRun("s/test", attempt, "error", { reason: "offline" }));
  expect(errorGroups(runs, "s/test/2")[0]?.id).toBe("s/test/2");
  expect(errorGroups(runs, "s/test/3")[0]?.id).toBe("s/test/1");
});

test("a live filter drops obsolete rows and appends new matches without reshuffling", () => {
  const first = stableOrder(["old", "a"], ["b", "new", "a"]);
  expect(first).toEqual(["a", "b", "new"]);
  expect(stableOrder(first, ["new", "b"])).toEqual(["b", "new"]);
});
