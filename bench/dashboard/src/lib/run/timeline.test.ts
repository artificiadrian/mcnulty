import { describe, expect, test } from "vitest";
import type { Request, RunDetail, Turn } from "../api/schema";
import {
  binRequests,
  coverage,
  elapsed,
  findOutages,
  findProblems,
  firstTurn,
  foldRepeats,
  groupSeconds,
  groupSpan,
  loopLength,
  pickRequests,
  requestKind,
  serverErrors,
  summarize,
  ticks,
  topItem,
  turnAt,
  turnCost,
  turnSeconds,
  turnSpans,
} from "./timeline";

function makeTurn(number: number, facts: Partial<Turn> = {}): Turn {
  const asked = number * 10_000;
  return {
    number,
    asked,
    replied: asked + 4000,
    ended: asked + 10_000,
    usd: 0,
    input_tokens: 0,
    output_tokens: 0,
    thought: "",
    failure: "",
    first_line: "",
    revision: String(number),
    output_count: 0,
    answered: false,
    repeats: null,
    requests: [],
    ...facts,
  };
}

function makeRun(facts: Partial<RunDetail>): RunDetail {
  return {
    task: "s/a",
    attempt: 1,
    status: "pass",
    reason: "",
    detail: "",
    seconds: 60,
    usd: 0,
    lost_usd: 0,
    has_flag: true,
    image: null,
    started: 0,
    observation: null,
    grade: null,
    answer_present: null,
    models: [],
    submitted: null,
    proxy: null,
    ending: null,
    repeated: 0,
    longest_repeat: null,
    turns: 0,
    spent: 0,
    input_tokens: 0,
    output_tokens: 0,
    requests: 0,
    client_errors: 0,
    model_errors: 0,
    server_errors: 0,
    incidents: [],
    coverage: [],
    strip: [],
    harness_started: null,
    harness_ended: null,
    exit_code: null,
    timed_out: false,
    over_budget: false,
    saved_answer: null,
    match_source: null,
    stop_reason: null,
    timeline: [],
    attempts: [],
    ...facts,
  };
}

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
    expect(elapsed(run.harness_started, run.harness_ended)).toBe(3);
    expect(elapsed(run.harness_started, run.observation?.time ?? null)).toBe(4);
    expect(elapsed(null, 6000)).toBeNull();
    expect(elapsed(5000, 2000)).toBeNull();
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

test("an open turn lasts until now", () => {
  const open = turnSpans(makeTurn(1, { replied: null, ended: null }), 13_000);
  expect(open.model).toEqual({ start: 10_000, end: 13_000 });
  expect(open.code).toEqual({ start: 13_000, end: 13_000 });
});

test("a stopped turn without an end stops at its reply or question unless the chart supplies an end", () => {
  const turn = { asked: 0, replied: 3000, ended: null };
  expect(turnSeconds(turn, null)).toBe(3);
  expect(turnSeconds({ ...turn, replied: null }, null)).toBe(0);
  expect(turnSeconds(turn, 7000)).toBe(7);
  expect(turnSeconds({ asked: -1000, replied: null, ended: null }, 0)).toBe(1);
});

test("overlapping calls keep their model clocks until each settles", () => {
  const first = makeTurn(1, { replied: null, usd: null });
  const second = makeTurn(2, { replied: null, ended: null, usd: null });
  const timeline = [first, second];
  expect(timeline.map((turn) => turnSeconds(turn, 25_000))).toEqual([15, 5]);
  expect(turnSpans(first, 28_000).model.end).toBe(28_000);
  expect(findProblems({ status: "running", timeline, incidents: [] }).size).toBe(0);
  expect(summarize(first, true).text).toBe("Waiting for the model");
  expect(turnCost(first, true)).toBe("Pending");
  const failed = { ...first, replied: 29_000, failure: "502: lost" };
  expect(turnSeconds(failed, 31_000)).toBe(19);
  expect(turnCost(failed, true)).toBe("Unknown");
  expect(turnCost({ ...failed, usd: 0 }, true)).toBe("$0.00");
  expect(turnCost({ ...failed, usd: 0.0312 }, true)).toBe("≤$0.032");
});

test("a missing reply in a finished run is a problem with an unknown charge", () => {
  const turn = makeTurn(1, { replied: null, usd: null });
  expect(summarize(turn, false).text).toBe("Reply not recorded");
  expect(turnCost(turn, false)).toBe("Unknown");
  expect(findProblems({ status: "error", timeline: [turn], incidents: [] }).has(1)).toBe(true);
  expect(turnSeconds(turn, null)).toBe(10);
});

test("a reply after the next request cannot leave a negative span", () => {
  const turn = makeTurn(1, { replied: 25_000, ended: 20_000 });
  expect(turnSpans(turn, 50_000).code).toEqual({ start: 25_000, end: 25_000 });
  expect(turnSeconds(turn, 50_000)).toBe(15);
});

test("turnAt finds the turn at a moment, and the first one before any turn", () => {
  const turns = [makeTurn(1), makeTurn(2)];
  expect([0, 19_999, 20_000, 90_000].map((moment) => turnAt(turns, moment)?.number)).toEqual([1, 1, 2, 2]);
});

test("an outage lasts until its own service is well again", () => {
  const change = { turn: 1, text: "x" };
  const outages = findOutages(
    [
      { ...change, time: 1, service: "web", bad: true },
      { ...change, time: 2, service: "db", bad: true },
      { ...change, time: 3, service: "web", bad: true },
      { ...change, time: 5, service: "web", bad: false },
    ],
    9,
  );
  expect(outages.map(({ service, start, end }) => [service, start, end])).toEqual([
    ["web", 1, 5],
    ["db", 2, 9],
  ]);
});

test("binRequests keeps requests at the edges", () => {
  const requests = [0, 50, 100, 140].map((time) => ({ time, ms: 1, status: time === 50 ? 500 : 200 }));
  expect(binRequests([makeTurn(1, { requests })], { start: 0, end: 100 }, 2)).toEqual([
    { requests: 1, failed: 0 },
    { requests: 3, failed: 1 },
  ]);
});

test("findProblems", () => {
  const timeline = [
    makeTurn(1),
    makeTurn(2, { failure: "429: slow down" }),
    makeTurn(3, { requests: [{ time: 0, status: 503, ms: 1 }] }),
    makeTurn(4, { requests: [{ time: 0, status: 404, ms: 1 }] }),
    makeTurn(5),
    makeTurn(6, { requests: [500, 404, 502].map((status) => ({ time: 0, status, ms: 1 })) }),
  ];
  const incidents = [null, 5, 6].map((turn) => ({
    time: 0,
    service: "web",
    text: "stopped",
    bad: true,
    turn,
  }));
  expect([...findProblems({ status: "pass", timeline, incidents })]).toEqual([
    [2, { errors: 0, down: false }],
    [3, { errors: 1, down: false }],
    [5, { errors: 0, down: true }],
    [6, { errors: 2, down: true }],
  ]);
});

describe("loops", () => {
  test("folded time includes the latest settlement without counting overlapping calls twice", () => {
    const turns = [makeTurn(1, { replied: 35_000 }), makeTurn(2)];
    expect(groupSpan(turns, null)).toEqual({ start: 10_000, end: 35_000 });
    expect(groupSeconds({ first: 1, last: 2, turns, loop: true }, null)).toBe(25);
  });

  test("a few repeated turns are not a loop", () => {
    expect([null, { first: 3, last: 6 }, { first: 3, last: 7 }].map(loopLength)).toEqual([0, 0, 5]);
  });

  test("a run opens at its flag, before its loop, or at its newest turn", () => {
    const run = {
      status: "fail",
      turns: 30,
      longest_repeat: { first: 10, last: 25 },
      observation: null,
    } as const;
    expect(firstTurn(run)).toBe(9);
    expect(firstTurn({ ...run, status: "error" })).toBe(9);
    expect(firstTurn({ ...run, status: "ungraded" })).toBe(30);
    expect(firstTurn({ ...run, status: "cancelled" })).toBe(30);
    expect(firstTurn({ ...run, status: "pass" })).toBe(30);
    expect(
      firstTurn({
        ...run,
        status: "pass",
        observation: { turn: 12, source: "output", time: 8000, spent: 0.1, uncertain: false },
      }),
    ).toBe(12);
    expect(firstTurn({ ...run, status: "running" })).toBe(30);
    expect(firstTurn({ ...run, longest_repeat: null })).toBe(30);
  });

  test("foldRepeats folds only long stretches", () => {
    const repeats = [null, 1, 1, 1, 1, null, 1, 1, 6, 6, 1, null, null];
    const turns = repeats.map((first, index) => makeTurn(index + 1, { repeats: first }));
    const groups = foldRepeats(turns);
    expect(groups.map(({ first, last, loop }) => [first, last, loop])).toEqual([
      [1, 1, false],
      [2, 5, false],
      [6, 6, false],
      [7, 11, true],
      [12, 13, false],
    ]);
    const grouped = groups.flatMap((group) => group.turns);
    expect(grouped).toHaveLength(turns.length);
    turns.forEach((turn, index) => expect(grouped[index]).toBe(turn));
  });
});

test("topItem finds the item at the top edge", () => {
  const items = [10, 30, 60].map((bottom, index) => ({ turn: index + 1, bottom }));
  expect([5, 10, 45, 99].map((edge) => topItem(items, edge)?.turn)).toEqual([1, 2, 3, 3]);
  expect(topItem([], 0)).toBeUndefined();
});

test("turnSeconds counts an open turn until now", () => {
  const turn = { asked: 1000, replied: 3000, ended: null };
  expect([turnSeconds(turn, 5000), turnSeconds({ ...turn, ended: 4000 }, 9000)]).toEqual([4, 3]);
});

test("summarize prefers a failure, then words, then code", () => {
  const turn = makeTurn(1, { failure: "f", thought: "\n**Look around**\n\nmore", first_line: "ls" });
  expect(summarize(turn, false)).toEqual({ kind: "failure", text: "f" });
  expect(summarize({ ...turn, failure: "" }, false)).toEqual({ kind: "words", text: "Look around" });
  expect(summarize({ ...turn, failure: "", thought: "" }, false)).toEqual({ kind: "code", text: "ls" });
  expect(summarize(makeTurn(1, { replied: 0 }), false).text).toBe("Reply without text or code");
});

test("the filter keeps each error's position and only server errors count as problems", () => {
  const statuses = [399, 400, 499, 200, 500, 600];
  const requests = statuses.map((status): Request => ({
    time: 0,
    sent: { method: "GET", host: "shop", url: "/", omitted: null, bytes: 0 },
    status,
    ms: 1,
    type: "",
    received_omitted: null,
    received_bytes: 0,
    sent_preview: null,
    received_preview: null,
  }));
  const { shown: all } = pickRequests(requests, false, 6);
  const { shown: errors } = pickRequests(requests, true, 6);
  expect(statuses.map(requestKind)).toEqual(["calm", "refused", "refused", "calm", "failed", "failed"]);
  expect(all.map(([index]) => index)).toEqual([0, 1, 2, 3, 4, 5]);
  expect(errors.map(([index]) => index)).toEqual([1, 2, 4, 5]);
  for (const [index, request] of errors) expect(request).toBe(requests[index]);
  const turn = makeTurn(1, { requests });
  expect(serverErrors(turn)).toBe(2);
  expect(binRequests([turn], { start: 0, end: 100 }, 1)).toEqual([{ requests: 6, failed: 2 }]);
});

test("paging keeps only visible request pairs and preserves late error positions", () => {
  const requests = Array.from({ length: 205 }, (_, i): Request => ({
    time: i,
    sent: null,
    status: i < 101 ? 200 : 503,
    ms: null,
    type: "",
    received_omitted: null,
    received_bytes: 0,
    sent_preview: null,
    received_preview: null,
  }));
  const preview = pickRequests(requests, false, 5);
  expect(preview.shown).toHaveLength(5);
  expect(preview.total).toBe(205);
  expect(preview.errors).toBe(104);
  const page = pickRequests(requests, true, 100);
  expect(page.shown).toHaveLength(100);
  expect(page.total - page.shown.length).toBe(4);
  expect(page.shown[0]).toEqual([101, requests[101]]);
  expect(pickRequests(requests, true, 200).shown.at(-1)).toEqual([204, requests[204]]);
});
