import { expect, test } from "vitest";
import { makeTurn } from "#lib/run/made-up.ts";
import { errorLine, hasMore, isEmpty } from "./contents";

test("a model error shows its message on one line", () => {
  expect(errorLine("upstream closed the connection")).toBe("upstream closed the connection");
  expect(errorLine("\n <html>\r\n<p>no</p>")).toBe("<html> <p>no</p>");
  expect(errorLine("a".repeat(301))).toBe(`${"a".repeat(300)}…`);
  expect(errorLine(" \n")).toBe("");
});

test("a turn has more to load once it called, printed, replied or shortened its context", () => {
  expect(hasMore(makeTurn(1))).toBe(false);
  for (const facts of [
    { first_line: "ls" },
    { output_count: 1 },
    { answered: true },
    { compaction: { kept: 0 } },
  ])
    expect(hasMore(makeTurn(1, facts))).toBe(true);
});

test("a turn is empty only without any part", () => {
  const nothing = { steps: [], chart: { size: 1, bars: [] }, packages: [] };
  expect(isEmpty(makeTurn(1), nothing)).toBe(true);
  expect(isEmpty(makeTurn(1, { thought: "Hm" }), nothing)).toBe(false);
  expect(isEmpty(makeTurn(1, { failure: { status: 500, message: "" } }), nothing)).toBe(false);
  expect(isEmpty(makeTurn(1), { ...nothing, chart: { size: 1, bars: [{ ms: 1, status: 200 }] } })).toBe(
    false,
  );
  expect(isEmpty(makeTurn(1), { ...nothing, packages: [{ time: 0, file: "a.whl", size: 1 }] })).toBe(false);
});
