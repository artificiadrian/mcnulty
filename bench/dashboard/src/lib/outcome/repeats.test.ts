import { expect, test } from "vitest";
import { loopLength } from "./repeats";

test("a few repeated turns are not a loop", () => {
  expect([null, { first: 3, last: 6 }, { first: 3, last: 7 }].map(loopLength)).toEqual([0, 0, 5]);
});
