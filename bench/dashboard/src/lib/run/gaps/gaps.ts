import type { GapLine } from "#lib/api/schema.ts";
import { count, plural } from "#lib/ui/format.ts";

/** What each kind of gap means. Only requests, packets and records are counted one by one. */
const words: Record<GapLine["kind"], (gap: GapLine) => string> = {
  requests: (gap) => `${plural(gap.count, "request")} could not be recorded`,
  packets: (gap) => `${plural(gap.count, "network packet")} missed, so requests can be missing`,
  details: () => "Details of some requests could not be recorded",
  responses: () => "Some responses without a status code could not be recorded",
  traffic: () => "Web traffic not recorded all the time",
  model: (gap) => `${plural(gap.count, "model record")} could not be read`,
  services: () => "Service events not recorded all the time",
  gateway: () => "Package downloads or flag checks can be missing",
  output: () => "Some files of the agent could not be saved",
  timeline: (gap) => `${plural(gap.count, "timeline event")} could not be read`,
  other: (gap) => `${plural(gap.count, "record")} missing`,
};

export function gapText(gap: GapLine) {
  return words[gap.kind](gap);
}

/** How much a turn's record lacks. */
export function gapCount(gaps: GapLine[]) {
  return gaps.reduce((sum, gap) => sum + gap.count, 0);
}

/** The exact reports, with a note when they stand for more. */
export function gapReports({ samples, count: total, kind }: GapLine) {
  const more = kind === "packets" ? 0 : total - samples.length;
  return more > 0 ? [...samples, `… and ${count(more)} alike`] : samples;
}
