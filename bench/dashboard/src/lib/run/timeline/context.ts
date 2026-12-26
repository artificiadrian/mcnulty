import type { Turn } from "#lib/api/schema.ts";
import type { Compacted } from "#lib/run/compactions.ts";
import { compact } from "#lib/ui/format.ts";
import type { Bar } from "./scale";

/** The context around a compaction, such as "66K → 11K", as far as it is known. A turn without a token count has 0. */
export function contextChange({ before, after }: Pick<Compacted, "before" | "after">) {
  if (!after) return before ? compact(before) : null;
  return `${before ? compact(before) : "Unknown"} → ${compact(after)}`;
}

/** A step line of each turn's input tokens, from an empty context to the run's largest. It breaks off at a turn without
 * a token count. The last turn lasts until `end`. */
export function contextPath(
  turns: Pick<Turn, "asked" | "replied" | "input_tokens" | "compaction">[],
  end: number,
  start: number,
  scale: number,
  { top, height }: Bar,
) {
  const largest = Math.max(1, ...turns.map((turn) => turn.input_tokens));
  const at = (moment: number) => ((moment - start) * scale).toFixed(2);
  return turns
    .map((turn, index) => {
      if (!turn.input_tokens) return "";
      // Between two pixels, a line of one pixel would look fainter in some steps than in others.
      const y = top + Math.round((1 - turn.input_tokens / largest) * (height - 1)) + 0.5;
      // The size after a compaction is unknown until the next turn.
      const last = turn.compaction ? (turn.replied ?? end) : end;
      const move = turns[index - 1]?.input_tokens ? "L" : "M";
      return `${move}${at(turn.asked)} ${y}H${at(Math.max(turn.asked, turns[index + 1]?.asked ?? last))}`;
    })
    .join("");
}
