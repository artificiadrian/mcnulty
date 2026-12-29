import type { BatchRun } from "#lib/api/schema.ts";
import { errorLabel } from "#lib/batch/tasks.ts";

export function attemptId(run: BatchRun) {
  return `${run.task}/${run.attempt}`;
}

export function errorGroups(runs: BatchRun[], issue: string | null = null) {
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

export type ErrorGroup = ReturnType<typeof errorGroups>[number];
