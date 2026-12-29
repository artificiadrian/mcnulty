import type { Turn, TurnDetail } from "#lib/api/schema.ts";
import { hasCall } from "#lib/run/turns.ts";

/** Whether loading the turn will bring a call, an output, a reply or a compaction. */
export function hasMore(turn: Pick<Turn, "first_line" | "compaction" | "answered" | "output_count">) {
  return hasCall(turn) || turn.compaction !== null || turn.answered;
}

/** Whether a loaded turn shows nothing below its header. */
export function isEmpty(
  turn: Pick<Turn, "thought" | "answered" | "failure" | "compaction" | "gaps">,
  {
    steps,
    chart,
    packages,
    flag_checks,
    callbacks,
  }: Pick<TurnDetail, "steps" | "chart" | "packages" | "flag_checks" | "callbacks">,
) {
  return (
    !turn.thought &&
    !turn.answered &&
    !turn.failure &&
    !turn.compaction &&
    !turn.gaps.length &&
    !steps.length &&
    !chart.bars.length &&
    !packages.length &&
    !flag_checks.total &&
    !callbacks.length
  );
}
