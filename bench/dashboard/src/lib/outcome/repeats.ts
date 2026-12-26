import type { Stretch } from "#lib/api/schema.ts";

/** Agents check some things twice, so only a longer stretch counts as a loop. */
export const shortestLoop = 5;

/** How many turns a stretch holds, or 0 when it is too short to be a loop. */
export function loopLength(stretch: Stretch | null) {
  const length = stretch ? stretch.last - stretch.first + 1 : 0;
  return length < shortestLoop ? 0 : length;
}
