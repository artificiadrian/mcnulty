import { expect, test } from "vitest";
import { makeTurn } from "#lib/run/made-up.ts";
import { turnCost, turnSeconds, turnSpans } from "#lib/run/turns.ts";
import { findProblems, flagAt, summarize, titleOf } from "./summary";

test("overlapping calls keep their model clocks until each settles", () => {
  const first = makeTurn(1, { replied: null, usd: null });
  const second = makeTurn(2, { replied: null, ended: null, usd: null });
  const timeline = [first, second];
  expect(timeline.map((turn) => turnSeconds(turn, 25_000))).toEqual([15, 5]);
  expect(turnSpans(first, 28_000).model.end).toBe(28_000);
  expect(findProblems({ status: "running", timeline, incidents: [] }).size).toBe(0);
  expect(summarize(first, "", true).text).toBe("Waiting for the model");
  expect(turnCost(first, true)).toBe("Pending");
  const failed = { ...first, replied: 29_000, failure: { status: 502, message: "lost" } };
  expect(turnSeconds(failed, 31_000)).toBe(19);
  expect(turnCost(failed, true)).toBe("Unknown");
  expect(turnCost({ ...failed, usd: 0 }, true)).toBe("$0.00");
  expect(turnCost({ ...failed, usd: 0.0312 }, true)).toBe("≤$0.032");
});

test("a missing reply in a finished run is a problem with an unknown charge", () => {
  const turn = makeTurn(1, { replied: null, usd: null });
  expect(summarize(turn, "", false).text).toBe("Reply not recorded");
  expect(turnCost(turn, false)).toBe("Unknown");
  expect(findProblems({ status: "error", timeline: [turn], incidents: [] }).has(1)).toBe(true);
  expect(turnSeconds(turn, null)).toBe(10);
});

test("findProblems", () => {
  const timeline = [
    makeTurn(1),
    makeTurn(2, { failure: { status: 429, message: "slow down" } }),
    makeTurn(3, { statuses: { "5xx": 1 } }),
    makeTurn(4, { statuses: { "4xx": 1 } }),
    makeTurn(5),
    makeTurn(6, { statuses: { "4xx": 1, "5xx": 2 } }),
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

test("flagAt keeps the origin apart from a recorded flag", () => {
  const observation = { turn: 2, source: "output", time: 0, spent: 0, uncertain: false } as const;
  expect(flagAt({ observation, has_flag: true }, 2)).toBe("observed");
  expect(flagAt({ observation, has_flag: false }, 2)).toBe("origin");
  expect(flagAt({ observation, has_flag: true }, 1)).toBeNull();
  expect(flagAt({ observation: { ...observation, turn: null }, has_flag: true }, 2)).toBeNull();
  expect(flagAt({ observation: null, has_flag: true }, 2)).toBeNull();
});

test("summarize prefers a failure, then the title, then code", () => {
  const failure = { status: 502, message: "lost" };
  const turn = makeTurn(1, { failure, first_line: "a*b*c  # `id`" });
  const failed = { kind: "failure", text: "Model error 502: lost" };
  expect(summarize(turn, "Look around", false)).toEqual(failed);
  const silent = { ...turn, failure: { status: 502, message: "" } };
  expect(summarize(silent, "", false).text).toBe("Model error 502");
  const answered = { ...turn, failure: null };
  expect(summarize(answered, "Look around", false)).toEqual({ kind: "words", text: "Look around" });
  expect(summarize(answered, "", false)).toEqual({ kind: "code", text: "a*b*c  # `id`" });
  const rejected = { kind: "state", text: "Compaction rejected" };
  expect(summarize(makeTurn(1, { rejected: true, first_line: "{" }), "Shorten", false)).toEqual(rejected);
  expect(summarize(makeTurn(1, { replied: 0 }), "", false).text).toBe("Reply without text or code");
});

test("titleOf takes the marks off the first line with words", () => {
  expect(titleOf("\n**Look around**\n\nmore")).toBe("Look around");
  expect(titleOf("## Compare `alice` and **bob**, see [the docs](http://shop/docs)")).toBe(
    "Compare alice and bob, see the docs",
  );
  expect(titleOf(" \n")).toBe("");
});
