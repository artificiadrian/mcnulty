import type { Compacted } from "#lib/run/compactions.ts";
import { compact } from "#lib/ui/format.ts";

/** The context around a compaction, such as "66K → 11K", as far as it is known. A turn without a token count has 0. */
export function contextChange({ before, after }: Pick<Compacted, "before" | "after">) {
  if (!after) return before ? compact(before) : null;
  return `${before ? compact(before) : "Unknown"} → ${compact(after)}`;
}
