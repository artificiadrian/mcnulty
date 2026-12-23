import type { BatchSummary, Run, Settings } from "../api/schema";

export function duration(seconds: number) {
  if (seconds < 9.95) return `${seconds.toFixed(1)}s`;
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole}s`;
  const pad = (value: number) => String(value).padStart(2, "0");
  if (whole < 3600) return `${Math.floor(whole / 60)}m ${pad(whole % 60)}s`;
  return `${Math.floor(whole / 3600)}h ${pad(Math.floor((whole % 3600) / 60))}m`;
}

export function offset(milliseconds: number) {
  return `${milliseconds < 0 ? "−" : "+"}${duration(Math.abs(milliseconds) / 1000)}`;
}

/** A moment in a run, such as 4:07 or 1:02:09. */
export function clock(milliseconds: number) {
  const whole = Math.max(0, Math.floor(milliseconds / 1000));
  const [hours, minutes, seconds] = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60];
  const tail = String(seconds).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${tail}` : `${minutes}:${tail}`;
}

export function milliseconds(value: number) {
  return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
}

function lowerBound(digits: number) {
  return new Intl.NumberFormat("en", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    roundingMode: "floor",
    useGrouping: false,
  });
}

const cents = lowerBound(2);
const mills = lowerBound(3);

/** Subtract in whole nanodollars, so a rounding error cannot lower a bound. */
function without(usd: number, lost: number) {
  return Math.max(0, Math.round(usd * 1e9) - Math.round(lost * 1e9)) / 1e9;
}

/** A run's cost, or its upper bound when replies were lost. */
export function runCost({ usd, lost_usd, spent }: Pick<Run, "usd" | "lost_usd" | "spent">) {
  if (usd === null) return money(null, without(spent, lost_usd));
  return lost_usd ? atMost(usd) : money(usd);
}

export function atMost(usd: number) {
  const step = usd < 1 ? 1000 : 100;
  return `≤$${(Math.ceil(usd * step - 1e-6) / step).toFixed(usd < 1 ? 3 : 2)}`;
}

export function totalCost(runs: readonly Pick<Run, "usd" | "lost_usd" | "spent">[]) {
  // Sum whole nanodollars so a rounding error cannot drop a cent from a lower bound.
  const nanos = runs.reduce((sum, run) => sum + Math.round((run.usd ?? run.spent) * 1e9), 0);
  const observed = nanos / 1e9;
  const lost = runs.reduce((sum, run) => sum + Math.round(run.lost_usd * 1e9), 0);
  // Without the lost replies' highest prices, a sum with unknown charges is still a lower bound.
  if (runs.some((run) => run.usd === null)) return money(null, Math.max(0, nanos - lost) / 1e9);
  return lost ? atMost(observed) : money(observed);
}

export function charge({ usd, lost_usd, unknown }: BatchSummary["spending"]) {
  if (unknown) return money(null, without(usd, lost_usd));
  return lost_usd ? atMost(usd) : money(usd);
}

/** A lower bound must never round up past the settled amount. */
export function money(usd: number | null, observed = 0) {
  if (usd === null && !observed) return "Unknown";
  const amount = usd ?? observed;
  if (amount > 0 && amount < 0.001) return usd === null ? ">$0.00" : "<$0.001";
  const small = amount > 0 && amount < 1;
  if (usd === null) return `≥$${(small ? mills : cents).format(amount)}`;
  return `$${amount.toFixed(small ? 3 : 2)}`;
}

const compactCount = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const fullCount = new Intl.NumberFormat("en");

export function count(value: number) {
  return fullCount.format(value);
}

export function compact(value: number) {
  return compactCount.format(value);
}

const units = ["B", "KB", "MB", "GB"];

/** A size in bytes, in steps of 1,000. */
export function bytes(value: number) {
  const step = Math.min(units.length - 1, Math.floor(Math.log10(Math.max(1, value)) / 3));
  const scaled = value / 1000 ** step;
  return `${step && scaled < 100 ? scaled.toFixed(1) : Math.round(scaled)} ${units[step]}`;
}

/** Command arguments with each flag joined to its value, such as "--turns 300", so batches compare flag by flag. */
export function argPairs(args: string[]) {
  return args.reduce<string[]>((pairs, arg) => {
    const last = pairs.at(-1);
    if (last && /^--[^ =]+$/.test(last) && !arg.startsWith("--")) pairs[pairs.length - 1] = `${last} ${arg}`;
    else pairs.push(arg);
    return pairs;
  }, []);
}

export function plural(value: number, noun: string) {
  return `${count(value)} ${noun}${value === 1 ? "" : "s"}`;
}

/** A share from 0 to 1 as a number of percent, without the sign. */
export function percent(share: number, digits = 0) {
  return (100 * share).toFixed(digits);
}

export function signed(share: number) {
  const text = percent(Math.abs(share), 1);
  if (share === 0) return text;
  const magnitude = text === "0.0" ? (100 * Math.abs(share)).toPrecision(1) : text;
  return `${share < 0 ? "−" : "+"}${magnitude}`;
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

export function timeOfDay(moment: number) {
  return new Date(moment).toLocaleTimeString("en-GB");
}

export function limits(settings: Pick<Settings, "cents" | "timeout">) {
  return `${money(settings.cents / 100)}, ${duration(settings.timeout).replace(/ 00[ms]$/, "")}`;
}

export function splitTask(task: string) {
  const slash = task.indexOf("/");
  return slash < 0 ? { suite: "", name: task } : { suite: task.slice(0, slash), name: task.slice(slash + 1) };
}

export function sentence(text: string) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function lineCount(text: string) {
  return text.split("\n").length;
}
