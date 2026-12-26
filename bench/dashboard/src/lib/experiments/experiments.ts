import type { BatchSummary } from "#lib/api/schema.ts";
import type { outcomeSegments } from "#lib/outcome/segments.ts";
import { statuses } from "#lib/outcome/status.ts";
import { count } from "#lib/ui/format.ts";

/** What a row calls its batch: the most telling name that is known. */
export function experimentLabel({ name, settings }: Pick<BatchSummary, "name" | "settings">) {
  return settings?.name || settings?.image || name;
}

/** The tasks of all suites together. */
export function taskCount({ scores }: Pick<BatchSummary, "scores">) {
  return scores.reduce((sum, score) => sum + score.tasks, 0);
}

/** The bar of outcomes in words. */
export function outcomeText(segments: ReturnType<typeof outcomeSegments>) {
  return segments.map(({ status, size }) => `${count(size)} ${statuses[status].word}`).join(" · ");
}
