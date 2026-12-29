import type { Hit, Place } from "#lib/api/schema.ts";
import { plural } from "#lib/ui/format.ts";

/** The part of a turn, as the transcript names it, and what a hit there counts. */
const places: Record<Place, { name: string; noun: string }> = {
  thought: { name: "Reasoning", noun: "message" },
  answer: { name: "Model reply", noun: "message" },
  code: { name: "Code", noun: "call" },
  output: { name: "Output", noun: "output" },
  request: { name: "Requests", noun: "request" },
  callback: { name: "Callbacks", noun: "callback" },
};

export function placeName(place: Place) {
  return places[place].name;
}

/** How many of the place hold the text, or empty for a single one. */
export function hitCount({ place, count }: Pick<Hit, "place" | "count">) {
  return count > 1 ? plural(count, places[place].noun) : "";
}

/** How much of the text before a match shows, so that the match stays in view in a narrow list. */
const lead = 24;

/** The excerpt on one line, with the start of what stands before the match left out. */
export function shortExcerpt({ before, match, after }: Hit["excerpt"]) {
  const line = before.replace(/\s+/g, " ");
  const start = line.length > lead ? `…${line.slice(-lead)}` : line;
  return { before: start, match: match.replace(/\s+/g, " "), after: after.replace(/\s+/g, " ") };
}

/** What the search found in all. */
export function summary(hits: Hit[]) {
  if (!hits.length) return "No matches";
  return `Found in ${plural(new Set(hits.map(({ turn }) => turn)).size, "turn")}`;
}
