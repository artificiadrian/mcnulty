import { describe, expect, test } from "vitest";
import fixture from "#lib/api/api.fixture.json";
import { stripColumns, stripIndex, stripPaths } from "./strip";

describe("strip", () => {
  const parts = [
    { first: 1, last: 3, requests: 0, failed: 0 },
    { first: 4, last: 6, requests: 900, failed: 450 },
  ];

  test("shows a part without requests and caps a loud one", () => {
    const paths = { calm: "M0 12h1v1h-1zM2 0h1v6h-1z", repeated: "", failed: "M2 6h1v7h-1z" };
    expect(stripPaths(parts, 13, null)).toEqual(paths);
  });

  test("sets a loop apart", () => {
    const calm = [parts[0], { first: 4, last: 9, requests: 0, failed: 0 }].filter((part) => !!part);
    expect(stripPaths(calm, 13, { first: 4, last: 9 }).repeated).toBe("M2 12h1v1h-1z");
  });

  test("finds the part of a turn", () => {
    expect([stripIndex(parts, 5), stripIndex(parts, null), stripIndex(parts, 7)]).toEqual([1, null, null]);
  });
});

test("the strip has room for every part the API sends", () => {
  expect(stripColumns).toBe(fixture.stripColumns);
});
