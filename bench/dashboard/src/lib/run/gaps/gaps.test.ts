import { render } from "svelte/server";
import { expect, test } from "vitest";
import type { GapLine } from "#lib/api/schema.ts";
import { makeRun, makeTurn } from "#lib/run/made-up.ts";
import TurnList from "#lib/run/turn-list/TurnList.svelte";
import { gapCount, gapReports, gapText } from "./gaps";
import Gaps from "./Gaps.svelte";

const report = "traffic recorder line 7 unreadable (ValidationError)";
const requests: GapLine = { kind: "requests", count: 26, samples: [report] };
const packets: GapLine = { kind: "packets", count: 1200, samples: ["traffic recorder missed 1200 packets"] };

test("a gap reads in plain words with its count", () => {
  expect(gapText(requests)).toBe("26 requests could not be recorded");
  expect(gapText({ ...requests, count: 1 })).toBe("1 request could not be recorded");
  expect(gapText(packets)).toContain("1,200 network packets");
  expect(gapCount([requests, packets])).toBe(1226);
});

test("the exact reports say how many they stand for", () => {
  expect(gapReports(requests)).toEqual([report, "… and 25 alike"]);
  expect(gapReports(packets)).toEqual(packets.samples);
});

test("the technical text waits until it is asked for", () => {
  const { body } = render(Gaps, { props: { gaps: [requests] } });
  expect(body).toContain("26 requests could not be recorded");
  expect(body).not.toContain("ValidationError");
});

test("the turn list marks a turn with gaps by their count alone", () => {
  const run = makeRun({ status: "fail", timeline: [makeTurn(1, { gaps: [requests] }), makeTurn(2)] });
  const props = {
    run,
    groups: [],
    now: 0,
    current: null,
    show: "all" as const,
    following: null,
    folds: new Set<number>(),
    onjump: () => undefined,
    onfilter: () => undefined,
    onfollow: () => undefined,
  };
  const groups = [{ first: 1, last: 2, loop: false, turns: run.timeline }];
  const { body } = render(TurnList, { props: { ...props, groups } as never });
  expect(body.match(/\d+ gaps?/g)).toEqual(["26 gaps"]);
  expect(body).not.toContain("ValidationError");
});
