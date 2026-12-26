import type { Turn, TurnDetail } from "#lib/api/schema.ts";

/** Whether loading the turn will bring a call, an output, a reply or a compaction. */
export function hasMore(turn: Pick<Turn, "first_line" | "compaction" | "answered" | "output_count">) {
  return turn.first_line !== "" || turn.compaction !== null || turn.answered || turn.output_count > 0;
}

/** Whether a loaded turn shows nothing below its header. */
export function isEmpty(
  turn: Pick<Turn, "thought" | "answered" | "failure" | "compaction">,
  { steps, chart, packages }: Pick<TurnDetail, "steps" | "chart" | "packages">,
) {
  return (
    !turn.thought &&
    !turn.answered &&
    !turn.failure &&
    !turn.compaction &&
    !steps.length &&
    !chart.bars.length &&
    !packages.length
  );
}
