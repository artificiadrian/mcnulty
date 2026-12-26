import { expect, test } from "vitest";
import { makeTurn } from "#lib/run/made-up.ts";
import { hasMore, isEmpty, splitThought } from "./contents";

test("a thought splits into paragraphs and titles", () => {
  expect(splitThought("**Reading the page**\n\nIt has a form.\nTwo fields.\n \n\n**Bold** start\n")).toEqual([
    { title: "Reading the page", text: "**Reading the page**" },
    { title: undefined, text: "It has a form.\nTwo fields." },
    { title: undefined, text: "**Bold** start" },
  ]);
  expect(splitThought(" \n\n ")).toEqual([]);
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
