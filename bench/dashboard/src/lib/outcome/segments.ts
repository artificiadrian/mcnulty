import type { Run, Status } from "#lib/api/schema.ts";
import { statusOrder } from "./status";

export function runSegments(runs: Pick<Run, "status">[]) {
  const counts: Partial<Record<Status, number>> = {};
  for (const { status } of runs) counts[status] = (counts[status] ?? 0) + 1;
  return outcomeSegments(counts);
}

/** Non-empty parts of the run strip, in the same order as its legend. */
export function outcomeSegments(counts: Partial<Record<Status, number>>) {
  let start = 0;
  return statusOrder.flatMap((status) => {
    const size = counts[status] ?? 0;
    const segment = { status, start, size };
    start += size;
    return size ? [segment] : [];
  });
}
