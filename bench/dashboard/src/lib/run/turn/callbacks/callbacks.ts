import { count } from "#lib/ui/format.ts";

/** How many callbacks a turn has, and how many of them the list shows when it lacks some. */
export function countShown(shown: number, total: number) {
  return total > shown ? `First ${count(shown)} of ${count(total)}` : count(shown);
}
