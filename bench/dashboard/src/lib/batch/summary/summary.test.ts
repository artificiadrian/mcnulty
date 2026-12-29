import { describe, expect, test } from "vitest";
import type { Run } from "#lib/api/schema.ts";
import { makeRun, makeUnread } from "#lib/outcome/made-up.ts";
import { runTime, submissions, suiteRows } from "./summary";

test("submission coverage counts assessed, eligible flag solves only", () => {
  const pass = makeRun("s/test", 1, "pass", { submission: "correct" });
  const excluded = [
    { ...pass, has_flag: false },
    makeRun("s/test", 2, "error", { grade: "pass", submission: "correct" }),
    makeRun("s/test", 3, "fail", { submission: "incorrect" }),
  ];
  expect(submissions(excluded)).toBeNull();
  expect(submissions([{ ...pass, submission: null }])).toEqual({ correct: 0, assessed: 0, unknown: 1 });
  const solved: Run[] = [pass, { ...pass, submission: null }, { ...pass, submission: "incorrect" }];
  expect(submissions([...excluded, ...solved])).toEqual({ correct: 1, assessed: 2, unknown: 1 });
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
      makeRun("y/a", 1, "error", { started: null }),
    ],
    comparison: {
      running: null,
      unread: 0,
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
  });

  test("without a baseline, each task's runs count once and unscored runs not at all", () => {
    const [x, y] = suiteRows({ ...batch, comparison: null });
    expect(x).toMatchObject({ cost: { value: (2 + 5) / 2 }, turns: { value: (3 + 6) / 2 } });
    expect(y).toMatchObject({
      score: { suite: "y" },
      cost: undefined,
      turns: undefined,
      change: undefined,
    });
  });

  test("only suites scored in both batches have a change", () => {
    const [x, y] = suiteRows(batch);
    expect(x?.change?.shared).toBe(2);
    expect(y?.change).toBeUndefined();
  });
});

describe("runTime", () => {
  const done = makeRun("s/a", 1, "pass", { seconds: 60 });

  test("a running run counts up to now, and one that has not started counts nothing", () => {
    const running = makeRun("s/b", 1, "running", { seconds: 0, started: 1000 });
    expect(runTime([done, running], 31_000, true)).toBe(runTime([{ ...done, seconds: 90 }], 0, true));
    expect(runTime([done, { ...running, started: null }], 31_000, true)).toBe(runTime([done], 0, true));
  });

  test("a run that Bench never finished makes the time a lower bound", () => {
    const cut = makeRun("s/b", 1, "incomplete", { seconds: 0, started: 1000 });
    expect(runTime([done, cut], 0, false)).toBe(`≥${runTime([done], 0, false)}`);
    expect(runTime([cut], 0, false)).toBe("Unknown");
  });

  test("an unfinished run whose timeline is still read makes the time a lower bound", () => {
    const unread = makeUnread("s/b", 1, "incomplete");
    expect(runTime([done, { ...unread, seconds: 0 }], 0, false)).toBe(`≥${runTime([done], 0, false)}`);
  });
});
