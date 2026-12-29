import { describe, expect, test } from "vitest";
import { down, makeRun, makeUnread } from "#lib/outcome/made-up.ts";
import { gradeNote, submission } from "#lib/outcome/status.ts";
import { find, start, tasks } from "./made-up";
import {
  arrange,
  countTasks,
  endingOf,
  groupByChange,
  groupTasks,
  mainRun,
  matchingRuns,
  pickTasks,
  stableOrder,
  type View,
} from "./tasks";

test("the saved answer determines submission independently of model replies and flag observations", () => {
  const run = makeRun("s/test", 1, "fail", { grade: "fail", ending: "reply" });
  expect(endingOf(run)).toBe("Agent finished");
  const stopped = { ...run, ending: "stopped" as const };
  expect(endingOf(stopped)).toBe("Stopped");
  expect(endingOf({ ...stopped, stop_reason: "turn_limit" })).toBe("Turn limit");
  expect(submission(run)).toBe("Submission unknown");
  const missing = { ...run, submission: "missing" as const };
  expect(endingOf(missing)).toBe("Agent finished");
  expect(submission(missing)).toBe("Not submitted · No report");
  const wrong = { ...missing, submission: "incorrect" as const };
  expect(submission(wrong)).toBe("Not submitted");
  expect(endingOf(wrong)).toBe("Wrong answer");
  expect(submission({ ...wrong, submission: "correct" })).toBe("Submitted");
  expect(submission({ ...wrong, has_flag: false })).toBeNull();
  const error = makeRun("s/test", 1, "error", { grade: "pass", submission: "incorrect" });
  expect(gradeNote(error)).toBe("Grade solved · excluded from score");
  expect(submission(error)).toBe("Not submitted");
});

describe("groupTasks", () => {
  test("uses the rates supplied by Bench", () => {
    expect(find("mixed").rate).toBe(0.5);
    expect(find("error").rate).toBeNull();
    expect(find("waiting").rate).toBeNull();
  });

  test("shows no facts of a cancelled run", () => {
    const [cancelled] = groupTasks({
      runs: [makeRun("s/stopped", 1, "cancelled")],
      tasks: {
        "s/stopped": { rate: null, before: null, change: null },
      },
    });
    expect(cancelled).toMatchObject({ rate: null, turns: null });
    expect(cancelled?.runs.map(endingOf)).toEqual([null]);
  });

  test("partial timelines keep their costs but do not lower mean turns", () => {
    const [task] = groupTasks({
      runs: [
        makeRun("s/a", 1, "pass", { usd: 1 }),
        makeRun("s/a", 2, "pass", { usd: 3, turns: 1, problem: "incomplete", complete: false }),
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
    expect(endingOf(makeRun("s/quiet", 1, "pass", { submission: "incorrect" }))).toBe("Not submitted");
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

test("a row opens the run its filter asks for, else the first that failed", () => {
  expect(mainRun(find("mixed"), "all")?.attempt).toBe(2);
  expect(mainRun(find("failed"), "down")?.attempt).toBe(2);
  expect(mainRun(find("solved"), "unsubmitted")?.attempt).toBe(1);
});

test("the matching runs are the attempts that a filter or search picks, and null without either", () => {
  const ids = (choice: Partial<View>) => {
    const runs = matchingRuns(tasks, { ...start, ...choice });
    return runs && [...runs].map((run) => `${run.task}/${run.attempt}`);
  };
  expect(ids({})).toBeNull();
  expect(ids({ filter: "failed" })).toEqual(["s/failed/1", "s/failed/2", "s/mixed/2"]);
  expect(ids({ query: "mixed" })).toEqual(["s/mixed/1", "s/mixed/2"]);
  expect(ids({ filter: "failed", query: "nothing" })).toEqual([]);
});

test("saved timeouts and charges include passes without timelines, independent of budget stops", () => {
  const task = {
    ...find("solved"),
    runs: [
      makeRun("s/solved", 1, "fail", { ending: "budget" }),
      makeRun("s/solved", 2, "pass", { timed_out: true, problem: "missing", complete: false }),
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
    proxy: { capacity: 1, log_unavailable: 0, budget: 0, reserved: 0, probes: 0 },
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
    startup: 0,
    harness: 0,
    unsubmitted: 1,
    mixed: 1,
    down: 1,
    error: 1,
    better: 1,
    worse: 1,
  });
});

test("repeated bad events count once until their service recovers", () => {
  const incidents = [down, { ...down, time: 1 }, { ...down, time: 2, bad: false }, { ...down, time: 3 }];
  const [task] = groupTasks({
    runs: [makeRun("s/a", 1, "fail", { incidents })],
    tasks: { "s/a": { rate: 0, before: null, change: null } },
  });
  expect(task?.outages).toBe(2);
  expect(task?.runs[0]).toMatchObject({ incidents: { length: 4 } });
});

test("a run whose timeline is still read shows its result and marks what is missing", () => {
  const unread = makeUnread("s/a", 2, "fail", { reason: "no answer submitted" });
  const [task] = groupTasks({
    runs: [makeRun("s/a", 1, "fail", { turns: 8, server_errors: 2 }), unread],
    tasks: { "s/a": { rate: 0, before: null, change: null } },
  });
  expect(task).toMatchObject({ unread: true, rate: 0, seconds: expect.any(Number) as number });
  expect(endingOf(unread)).toBe("No answer submitted");
  expect(matchingRuns(task ? [task] : [], { filter: "failed", query: "" })?.has(unread)).toBe(true);
  expect(matchingRuns(task ? [task] : [], { filter: "server", query: "" })?.has(unread)).toBe(false);
});

test("a live filter drops obsolete rows and appends new matches without reshuffling", () => {
  const first = stableOrder(["old", "a"], ["b", "new", "a"]);
  expect(first).toEqual(["a", "b", "new"]);
  expect(stableOrder(first, ["new", "b"])).toEqual(["b", "new"]);
});

test("tasks are picked in the order of their ids, without those that are gone", () => {
  expect(pickTasks(tasks, ["s/mixed", "s/gone", "s/error"])).toEqual([find("mixed"), find("error")]);
});
