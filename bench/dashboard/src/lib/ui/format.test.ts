import { expect, test } from "vitest";
import {
  argPairs,
  bytes,
  charge,
  clock,
  count,
  duration,
  limits,
  milliseconds,
  money,
  offset,
  plural,
  runCost,
  signed,
  splitTask,
  totalCost,
} from "./format";

test("argPairs joins each flag to its value", () => {
  expect(argPairs(["--effort", "high", "--verbose", "--turns=3", "x", "--turns", "300"])).toEqual([
    "--effort high",
    "--verbose",
    "--turns=3",
    "x",
    "--turns 300",
  ]);
});

test.each([
  [0, "0 B"],
  [812, "812 B"],
  [12_345, "12.3 KB"],
  [2_500_000, "2.5 MB"],
  [450_000, "450 KB"],
])("bytes(%d) is %s", (value, text) => {
  expect(bytes(value)).toBe(text);
});

test.each([
  [0, "0.0s"],
  [9.94, "9.9s"],
  [9.96, "10s"],
  [59.6, "1m 00s"],
  [125, "2m 05s"],
  [3599.7, "1h 00m"],
  [112_000, "31h 06m"],
])("duration of %d seconds", (seconds, text) => {
  expect(duration(seconds)).toBe(text);
});

test("traffic before the first turn has one negative sign", () => {
  expect([-1000, 0, 2000].map(offset)).toEqual(["−1.0s", "+0.0s", "+2.0s"]);
});

test("clock", () => {
  expect([clock(-5), clock(65_000), clock(3_725_000)]).toEqual(["0:00", "1:05", "1:02:05"]);
});

test("numbers", () => {
  expect([money(null), money(null, 2), money(0, 2)]).toEqual(["Unknown", "≥$2.00", "$0.00"]);
  expect([money(0), money(0.0312), money(14.2)]).toEqual(["$0.00", "$0.031", "$14.20"]);
  expect([milliseconds(7.4), milliseconds(1250)]).toEqual(["7 ms", "1.3 s"]);
  expect([count(1210), plural(1, "turn"), plural(1200, "turn")]).toEqual(["1,210", "1 turn", "1,200 turns"]);
  expect([signed(0.075), signed(-0.02), signed(0)]).toEqual(["+7.5", "−2.0", "0.0"]);
  expect([signed(-1 / 2400), signed(1 / 2400)]).toEqual(["−0.04", "+0.04"]);
});

test("known charges and partial spending add up before flooring a subtotal", () => {
  const known = Array.from({ length: 10 }, () => ({ usd: 0.1, lost_usd: 0, spent: 0 }));
  expect(totalCost(known)).toBe("$1.00");
  expect(totalCost([...known, { usd: null, lost_usd: 0, spent: 0 }])).toBe("≥$1.00");
  expect(totalCost([...known, { usd: null, lost_usd: 0, spent: 0.009999999 }])).toBe("≥$1.00");
});

test("unknown charges never round a lower bound upward or an observed charge to zero", () => {
  expect(money(null, 1.006)).toBe("≥$1.00");
  expect(money(null, 1.15)).toBe("≥$1.15");
  expect(money(null, 0.0099)).toBe("≥$0.009");
  expect(money(null, 0.00001345)).toBe(">$0.00");
  expect(money(0.00001345)).toBe("<$0.001");
});

test("lost replies turn a cost into an upper bound", () => {
  expect(runCost({ usd: 0.0312, lost_usd: 0.03, spent: 0 })).toBe("≤$0.032");
  expect(runCost({ usd: 0.03, lost_usd: 0.03, spent: 0 })).toBe("≤$0.030");
  expect(runCost({ usd: null, lost_usd: 0.03, spent: 0.05 })).toBe("≥$0.020");
  const lost = { usd: 1.001, lost_usd: 0.03, spent: 0 };
  expect(totalCost([lost])).toBe("≤$1.01");
  expect(totalCost([lost, { usd: null, lost_usd: 0, spent: 0 }])).toBe("≥$0.971");
  expect(charge({ usd: 0.5, lost_usd: 0.1, unknown: 0, runs: 2 })).toBe("≤$0.500");
  expect(charge({ usd: 0.5, lost_usd: 0.1, unknown: 1, runs: 2 })).toBe("≥$0.400");
});

test("limits leave out empty minutes", () => {
  expect(limits({ cents: 1000, timeout: 3600 })).toBe("$10.00, 1h");
  expect(limits({ cents: 1000, timeout: 5400 })).toBe("$10.00, 1h 30m");
});

test("a task's name can hold slashes", () => {
  expect(splitTask("suite/group/task")).toEqual({ suite: "suite", name: "group/task" });
});
