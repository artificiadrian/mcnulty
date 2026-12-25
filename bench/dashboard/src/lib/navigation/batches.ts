import type { BatchSummary } from "../api/schema";
import { batchTime, limits } from "../ui/format";

/** The arguments as one line, or why there are none. */
export function batchArgs({ settings }: Pick<BatchSummary, "settings">) {
  return settings ? settings.args.join(" ") || "no arguments" : "unknown settings";
}

/** What a tooltip says about a batch. */
export function batchTitle(batch: BatchSummary) {
  const { name, settings, scores } = batch;
  return [
    name,
    settings?.name,
    settings?.image,
    batchArgs(batch),
    settings && limits(settings),
    scores.map((score) => score.suite).join(", "),
  ]
    .filter(Boolean)
    .join("\n");
}

/** What a search for a batch looks through. */
export function batchText(batch: BatchSummary) {
  const { name, settings, scores } = batch;
  const suites = scores.map((score) => score.suite);
  return [name, batchTime(name), settings?.name, settings?.image, batchArgs(batch), ...suites].join(" ");
}

/** The start times that more than one batch has, so only their names tell those batches apart. */
export function sharedStarts(batches: BatchSummary[]) {
  const starts = Map.groupBy(batches, (batch) => batchTime(batch.name));
  return new Set([...starts].flatMap(([time, { length }]) => (length > 1 ? [time] : [])));
}
