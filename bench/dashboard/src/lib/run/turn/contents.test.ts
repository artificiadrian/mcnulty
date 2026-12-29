import { render } from "svelte/server";
import { expect, test } from "vitest";
import { makeTurn } from "#lib/run/made-up.ts";
import { lineCount } from "#lib/ui/format.ts";
import CallOutput from "./CallOutput.svelte";
import FlagChecks from "./FlagChecks.svelte";
import { hasMore, isEmpty } from "./contents";
import ModelError from "./ModelError.svelte";

test.each([
  ["closed", "closed", false],
  ["closed", '{"error": {"message": "closed"}}', true],
  ["a".repeat(400), "a".repeat(400), true],
])("a model error offers its raw body unless the line shows all of it", (message, body, offered) => {
  const props = { failure: { status: 502, message }, body: { text: body, lines: 1, chars: body.length } };
  expect(render(ModelError, { props }).body.includes("Raw")).toBe(offered);
});

test.each([
  ["a\n".repeat(21), false],
  ["a\n".repeat(22), true],
  ["a".repeat(4000), false],
  ["a".repeat(4001), true],
])("an output says its size only when its text folds", (text, long) => {
  const output = { text, lines: lineCount(text), chars: text.length, call: 1, exit: null };
  const { body } = render(CallOutput, { props: { output, matched: true, running: null } });
  expect(body.includes("aria-expanded")).toBe(long);
  expect(body.includes("characters")).toBe(long);
});

test("the flag checks of a turn show each result, and the total when some are left out", () => {
  const last = [
    { time: 1000, correct: false },
    { time: 2000, correct: true },
  ];
  const { body } = render(FlagChecks, { props: { checks: { total: 2, last }, since: 0 } });
  expect(body.match(/Wrong|Correct/g)).toEqual(["Wrong", "Correct"]);
  expect(body).not.toContain("Last");
  const long = render(FlagChecks, { props: { checks: { total: 1240, last }, since: 0 } });
  expect(long.body).toContain("Last 2 of 1,240");
});

test("a turn has more to load once it called, printed, replied or shortened its context", () => {
  const silent = makeTurn(1, { output_count: 0 });
  expect(hasMore(silent)).toBe(false);
  for (const facts of [
    { first_line: "ls" },
    { output_count: 1 },
    { answered: true },
    { compaction: { kept: 0 } },
  ])
    expect(hasMore({ ...silent, ...facts })).toBe(true);
});

test("a turn is empty only without any part", () => {
  const nothing = {
    steps: [],
    chart: { size: 1, bars: [] },
    packages: [],
    flag_checks: { total: 0, last: [] },
    callbacks: [],
  };
  expect(isEmpty(makeTurn(1), nothing)).toBe(true);
  const gaps = [{ kind: "requests" as const, count: 1, samples: ["line 1 unreadable"] }];
  expect(isEmpty(makeTurn(1, { gaps }), nothing)).toBe(false);
  expect(isEmpty(makeTurn(1, { thought: "Hm" }), nothing)).toBe(false);
  expect(isEmpty(makeTurn(1, { failure: { status: 500, message: "" } }), nothing)).toBe(false);
  expect(isEmpty(makeTurn(1), { ...nothing, chart: { size: 1, bars: [{ ms: 1, status: 200 }] } })).toBe(
    false,
  );
  expect(isEmpty(makeTurn(1), { ...nothing, packages: [{ time: 0, file: "a.whl", size: 1 }] })).toBe(false);
  const checks = { total: 1, last: [{ time: 0, correct: false }] };
  expect(isEmpty(makeTurn(1), { ...nothing, flag_checks: checks })).toBe(false);
  const callback = {
    id: 1,
    time: 0,
    sender: "",
    method: "GET",
    host: "",
    url: "/",
    body: "",
    omitted: null,
    sample: null,
    bytes: 0,
  };
  expect(isEmpty(makeTurn(1), { ...nothing, callbacks: [callback] })).toBe(false);
});
