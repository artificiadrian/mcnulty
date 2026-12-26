import { expect, test } from "vitest";
import { outline, placeLabels, sideOf } from "./marks";

test("a label turns left where the right has no room", () => {
  expect([0, 900, 901].map((x) => sideOf(x, 100, 1000))).toEqual(["right", "right", "left"]);
});

test("labels stand on the right, and on the left at the end of the chart", () => {
  expect(placeLabels([200, 950], 70, [], 1000)).toEqual(["right", "left"]);
});

test("two close lines turn their labels away from each other", () => {
  expect(placeLabels([500, 530], 70, [], 1000)).toEqual(["left", "right"]);
});

test("a label between two close lines gives way", () => {
  expect(placeLabels([500, 530, 560], 70, [], 1000)).toEqual(["left", null, "right"]);
});

test("a label turns away from a taken place, and gives way where both sides are taken", () => {
  expect(placeLabels([480], 70, [{ start: 500, end: 700 }], 1000)).toEqual(["left"]);
  expect(placeLabels([600], 70, [{ start: 500, end: 700 }], 1000)).toEqual([null]);
  expect(placeLabels([30], 70, [{ start: 40, end: 240 }], 1000)).toEqual([null]);
});

test("the later of two labels gives way when only one fits", () => {
  expect(placeLabels([500, 600], 70, [{ start: 660, end: 800 }], 1000)).toEqual(["right", null]);
});

test("an outline ends at its line on whole pixels and never closes", () => {
  const bar = { top: 18, height: 12 };
  expect(outline({ start: 1000, end: 3000 }, 1000, 0.0102, bar)).toEqual({
    left: 0.5,
    right: 20.5,
    top: 18.5,
    width: 20,
    height: 11,
  });
  expect(outline({ start: 2000, end: 2010 }, 1000, 0.01, bar)).toMatchObject({ left: 8.5, right: 10.5 });
});
