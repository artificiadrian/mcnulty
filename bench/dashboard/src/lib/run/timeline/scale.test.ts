import { describe, expect, test } from "vitest";
import { makeRun, makeTurn } from "#lib/run/made-up.ts";
import { secondsBetween } from "#lib/run/turns.ts";
import { binTraffic, callbackPath, coverage, requestPaths, spanPath, ticks, turnAt } from "./scale";

describe("coverage", () => {
  test("ends with the harness", () => {
    expect(coverage(makeRun({ harness_ended: 45_000 }), 0)).toEqual({ start: 0, end: 45_000 });
  });

  test("includes late evidence without extending harness duration", () => {
    const run = makeRun({
      harness_started: 2000,
      harness_ended: 5000,
      observation: { turn: null, source: "refusal", time: 6000, spent: 0.1, uncertain: true },
    });
    expect(coverage(run, 0).end).toBe(6000);
    const late = makeTurn(1, { asked: 2500, replied: 8000, ended: 5000 });
    expect(coverage({ ...run, timeline: [late] }, 0).end).toBe(8000);
    expect(secondsBetween(run.harness_started, run.harness_ended)).toBe(3);
    expect(secondsBetween(run.harness_started, run.observation?.time ?? null)).toBe(4);
    expect(secondsBetween(null, 6000)).toBeNull();
    expect(secondsBetween(5000, 2000)).toBeNull();
  });

  test("of a live run stays the same until the time passes a round moment", () => {
    const run = makeRun({ status: "running" });
    expect(coverage(run, 61_000)).toEqual(coverage(run, 69_000));
    expect(coverage(run, 61_000).end).toBeGreaterThanOrEqual(61_000);
  });
});

test("ticks are round and stay inside", () => {
  expect(ticks({ start: 7000, end: 67_000 }, 6)).toEqual([0, 10_000, 20_000, 30_000, 40_000, 50_000, 60_000]);
});

test("turnAt finds the turn at a moment, and the first one before any turn", () => {
  const turns = [makeTurn(1), makeTurn(2)];
  expect([0, 19_999, 20_000, 90_000].map((moment) => turnAt(turns, moment)?.number)).toEqual([1, 1, 2, 2]);
});

test("binTraffic keeps traffic at the edges", () => {
  const traffic = [0, 50, 100, 140].map((time) => ({
    time,
    requests: 1,
    failed: time === 50 ? 1 : 0,
    callbacks: 2,
  }));
  expect(binTraffic(traffic, { start: 0, end: 100 }, 2)).toEqual([
    { requests: 1, failed: 0, callbacks: 2 },
    { requests: 3, failed: 1, callbacks: 6 },
  ]);
});

test("spanPath leaves a pixel between neighbours and keeps the shortest span visible", () => {
  const spans = [
    { start: 1000, end: 2000 },
    { start: 2000, end: 2000 },
  ];
  expect(spanPath(spans, 1000, 0.01, { top: 18, height: 12 })).toBe(
    "M0.00 18h9.00v12h-9.00zM10.00 18h0.75v12h-0.75z",
  );
});

test("requestPaths stacks requests on their server errors and leaves empty slices out", () => {
  const bins = [
    { requests: 40, failed: 20, callbacks: 0 },
    { requests: 0, failed: 0, callbacks: 0 },
    { requests: 10, failed: 0, callbacks: 0 },
    { requests: 10, failed: 10, callbacks: 0 },
  ];
  expect(requestPaths(bins, 4, { top: 50, height: 12 })).toEqual({
    calm: "M0 50h3v6h-3zM8 56h3v6h-3z",
    failed: "M0 56h3v6h-3zM12 56h3v6h-3z",
  });
  expect(requestPaths([{ requests: 1, failed: 0, callbacks: 0 }], 4, { top: 50, height: 12 }).calm).toMatch(
    /^M0 58\.2/,
  );
});

test("a slice with only callbacks draws nothing among the requests", () => {
  const bins = [{ requests: 0, failed: 0, callbacks: 3 }];
  expect(requestPaths(bins, 4, { top: 50, height: 12 })).toEqual({ calm: "", failed: "" });
});

test("callbackPath marks only the slices with callbacks, all at one size", () => {
  const bins = [0, 1, 0, 50].map((callbacks) => ({ requests: 9, failed: 0, callbacks }));
  expect(callbackPath(bins, 4, { top: 82, height: 12 })).toBe("M4 82h3v12h-3zM12 82h3v12h-3z");
  expect(callbackPath([{ requests: 9, failed: 1, callbacks: 0 }], 4, { top: 82, height: 12 })).toBe("");
});
