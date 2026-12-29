import type { BatchDetail, BatchRun } from "#lib/api/schema.ts";
import { names } from "#lib/batch/tasks.ts";
import { splitTask } from "#lib/outcome/task.ts";
import { elapsed } from "#lib/ui/format.ts";

export function submissions(runs: BatchRun[]) {
  const solved = runs.filter((run) => run.has_flag && run.status === "pass");
  if (!solved.length) return null;
  const assessed = solved.filter((run) => run.submission !== null);
  return {
    correct: assessed.filter((run) => run.submission === "correct").length,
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
        unread: own.some((run) => !run.read),
        cost: cost[score.suite],
        turns: turns[score.suite],
      };
    });
}

export type SuiteRow = ReturnType<typeof suiteRows>[number];

/** A lower bound when Bench was killed during a run, because that run's time was not saved. */
export function runTime(runs: BatchRun[], now: number, live: boolean) {
  const seconds = runs.reduce(
    (sum, run) =>
      sum +
      run.seconds +
      (run.status === "running" && run.read && run.started !== null
        ? Math.max(0, now - run.started) / 1000
        : 0),
    0,
  );
  const cut = runs.some((run) => run.status === "incomplete" && (!run.read || run.started !== null));
  return `${cut && seconds ? "≥" : ""}${elapsed(seconds, live)}`;
}
