export function duration(seconds: number) {
  if (seconds < 9.95) return `${seconds.toFixed(1)}s`;
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole}s`;
  const pad = (value: number) => String(value).padStart(2, "0");
  if (whole < 3600) return `${Math.floor(whole / 60)}m ${pad(whole % 60)}s`;
  return `${Math.floor(whole / 3600)}h ${pad(Math.floor((whole % 3600) / 60))}m`;
}

/** How long work took so far. Nothing is known about a run whose Bench process was killed. */
export function elapsed(seconds: number, live: boolean) {
  return seconds || live ? duration(seconds) : "Unknown";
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

export function atMost(usd: number) {
  const step = usd < 1 ? 1000 : 100;
  return `≤$${(Math.ceil(usd * step - 1e-6) / step).toFixed(usd < 1 ? 3 : 2)}`;
}

/** A lower bound must never round up past the settled amount. */
export function money(usd: number | null, observed = 0) {
  if (usd === null && !observed) return "Unknown";
  const amount = usd ?? observed;
  if (amount > 0 && amount < 0.001) return usd === null ? "≥$0.00" : "<$0.001";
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

/** How much of a text arrived, such as "100K of 2.5M characters", or undefined when all of it did. */
export function cutOf({ text, chars }: { text: string; chars: number }) {
  return chars > text.length ? `${compact(text.length)} of ${compact(chars)} characters` : undefined;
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

export function timeOfDay(moment: number) {
  return new Date(moment).toLocaleTimeString("en-GB");
}

export function sentence(text: string) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function lineCount(text: string) {
  return text.split("\n").length;
}

/** How many lines of a folded text stay in view. */
export const openLines = 18;

/** Whether a text starts folded. A fold that hides only a few lines would save nothing. */
export function startsFolded(text: string, lines = lineCount(text)) {
  return lines > openLines + 4 || text.length > 4000;
}

/** Splits a value into its digits and the units and signs around them. Text without a digit has no units. */
export function valueParts(text: string) {
  if (!/\d/.test(text)) return [{ part: text, unit: false }];
  const parts = text.split(/([\d.,]+)/).filter(Boolean);
  return parts.map((part) => ({ part, unit: !/^[\d.,]+$/.test(part) }));
}
