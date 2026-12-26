import { expect, test } from "vitest";
import type { Status } from "#lib/api/schema.ts";
import { makeRun, runs } from "./made-up";
import { runSegments } from "./segments";

test("the strip counts attempts across suites and omits empty statuses", () => {
  expect(runSegments([])).toEqual([]);
  expect(runSegments([...runs, makeRun("other/task", 1, "running")])).toEqual([
    { status: "pass", start: 0, size: 3 },
    { status: "fail", start: 3, size: 3 },
    { status: "error", start: 6, size: 1 },
    { status: "running", start: 7, size: 1 },
    { status: "waiting", start: 8, size: 1 },
  ]);
});

test("the strip keeps the legend order even when every status occurs", () => {
  const order: Status[] = ["pass", "fail", "error", "cancelled", "running", "waiting", "incomplete"];
  const segments = runSegments(order.map((status, i) => makeRun("s/task", i + 1, status)).reverse());
  expect(segments.map(({ status }) => status)).toEqual(order);
});
