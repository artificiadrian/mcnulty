import { expect, test } from "vitest";
import { topItem } from "./top";

test("topItem finds the item at the top edge", () => {
  const items = [10, 30, 60].map((bottom, index) => ({ turn: index + 1, bottom }));
  expect([5, 10, 45, 99].map((edge) => topItem(items, edge)?.turn)).toEqual([1, 2, 3, 3]);
  expect(topItem([], 0)).toBeUndefined();
});
