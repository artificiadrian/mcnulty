import { describe, expect, test } from "vitest";
import { makeTurn } from "./made-up";
import { firstTurn, foldRepeats, groupSeconds, groupSpan, turnSeconds, turnSpans, modelError } from "./turns";

test("an open turn lasts until now", () => {
  const open = turnSpans(makeTurn(1, { replied: null, ended: null }), 13_000);
  expect(open.model).toEqual({ start: 10_000, end: 13_000 });
  expect(open.code).toEqual({ start: 13_000, end: 13_000 });
});

test("a stopped turn without an end stops at its reply or question unless the chart supplies an end", () => {
  const turn = makeTurn(1, { asked: 0, replied: 3000, ended: null });
  expect(turnSeconds(turn, null)).toBe(3);
  expect(turnSeconds({ ...turn, replied: null }, null)).toBe(0);
  expect(turnSeconds(turn, 7000)).toBe(7);
  expect(turnSeconds({ ...turn, asked: -1000, replied: null }, 0)).toBe(1);
});

test("a reply after the next request cannot leave a negative span", () => {
  const turn = makeTurn(1, { replied: 25_000, ended: 20_000 });
  expect(turnSpans(turn, 50_000).code).toEqual({ start: 25_000, end: 25_000 });
  expect(turnSeconds(turn, 50_000)).toBe(15);
});

test("the wait after a reply without a call is no code", () => {
  const silent = makeTurn(1, { first_line: "", output_count: 0, ended: 31_000 });
  expect(turnSpans(silent, null).code).toEqual({ start: 14_000, end: 14_000 });
  expect(turnSeconds({ ...silent, ended: null }, 60_000)).toBe(4);
  const failed = { ...silent, failure: { status: 502, message: "lost" } };
  expect(turnSeconds(failed, null)).toBe(4);
  // An output without its call still shows that code ran.
  expect(turnSeconds({ ...silent, output_count: 1 }, null)).toBe(21);
  expect(turnSeconds({ ...silent, first_line: "print(1)" }, null)).toBe(21);
});

describe("loops", () => {
  test("folded time includes the latest settlement without counting overlapping calls twice", () => {
    const turns = [makeTurn(1, { replied: 35_000 }), makeTurn(2)];
    expect(groupSpan(turns, null)).toEqual({ start: 10_000, end: 35_000 });
    expect(groupSeconds({ first: 1, last: 2, turns, loop: true }, null)).toBe(25);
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

  test("a compaction stands between the folds around it", () => {
    const turns = Array.from({ length: 13 }, (_, index) =>
      makeTurn(index + 1, index === 6 ? { compaction: { kept: 2 } } : { repeats: 1 }),
    );
    expect(foldRepeats(turns).map(({ first, last, loop }) => [first, last, loop])).toEqual([
      [1, 6, true],
      [7, 7, false],
      [8, 13, true],
    ]);
  });
});

test("turnSeconds counts an open turn until now", () => {
  const turn = makeTurn(1, { asked: 1000, replied: 3000, ended: null });
  expect([turnSeconds(turn, 5000), turnSeconds({ ...turn, ended: 4000 }, 9000)]).toEqual([4, 3]);
});

test("a model error is one line with its status and message", () => {
  const text = (message: string) => modelError({ status: 502, message });
  expect(text("upstream closed the connection")).toBe("Model error 502: upstream closed the connection");
  expect(text("\n <html>\r\n<p>no</p>")).toBe("Model error 502: <html> <p>no</p>");
  expect(text("a".repeat(301))).toBe(`Model error 502: ${"a".repeat(300)}…`);
  expect(text(" \n")).toBe("Model error 502");
});
