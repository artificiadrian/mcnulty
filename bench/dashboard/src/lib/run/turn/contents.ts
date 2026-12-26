import type { Output, Turn, TurnDetail } from "#lib/api/schema.ts";

/** A model error's message on one line. An error page can be long, and the raw body holds all of it. */
export function errorLine(message: string) {
  const most = 300;
  const line = message.trim().replace(/\s+/g, " ");
  return line.length > most ? `${line.slice(0, most)}…` : line;
}

/** Whether `LongText` folds an output. A test holds the two together. */
export function folds({ text, lines }: Pick<Output, "text" | "lines">) {
  return lines > 22 || text.length > 4000;
}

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
