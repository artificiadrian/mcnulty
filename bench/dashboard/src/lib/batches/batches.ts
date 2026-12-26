import type { BatchState, BatchSummary, Settings } from "#lib/api/schema.ts";
import { duration, money } from "#lib/ui/format.ts";

export const batchStates = {
  running: "Running",
  stopped: "Stopped early",
  completed: "Completed",
} satisfies Record<BatchState, string>;

/** Command arguments with each flag joined to its value, such as "--turns 300", so batches compare flag by flag. */
export function argPairs(args: string[]) {
  return args.reduce<string[]>((pairs, arg) => {
    const last = pairs.at(-1);
    if (last && /^--[^ =]+$/.test(last) && !arg.startsWith("--")) pairs[pairs.length - 1] = `${last} ${arg}`;
    else pairs.push(arg);
    return pairs;
  }, []);
}

const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const hour = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

/** A batch's name is its start in UTC; the page shows local time. */
export function batchTime(name: string) {
  const parts = /^(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)/.exec(name);
  if (!parts) return name;
  const [year = 0, month = 1, date = 1, hours = 0, minutes = 0] = parts.slice(1).map(Number);
  const start = new Date(Date.UTC(year, month - 1, date, hours, minutes));
  return `${day.format(start)}, ${hour.format(start)}`;
}

export function limits(settings: Pick<Settings, "cents" | "timeout">) {
  return `${money(settings.cents / 100)}, ${duration(settings.timeout).replace(/ 00[ms]$/, "")}`;
}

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

/** Names the open batch and its baseline in a list of batches. */
export function batchTags(batch: string, against: string | null): Record<string, string> {
  return against ? { [batch]: "Batch", [against]: "Baseline" } : { [batch]: "Batch" };
}
