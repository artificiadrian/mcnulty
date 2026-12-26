import { describe, expect, test } from "vitest";
import { makeRun, makeTurn } from "#lib/run/made-up.ts";
import { secondsBetween } from "#lib/run/turns.ts";
import { binRequests, coverage, ticks, turnAt } from "./scale";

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

test("binRequests keeps requests at the edges", () => {
  const traffic = [0, 50, 100, 140].map((time) => ({ time, requests: 1, failed: time === 50 ? 1 : 0 }));
  expect(binRequests(traffic, { start: 0, end: 100 }, 2)).toEqual([
    { requests: 1, failed: 0 },
    { requests: 3, failed: 1 },
  ]);
});
