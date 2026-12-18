import { expect, test } from "vitest";
import {
  argPairs,
  bytes,
  cause,
  clock,
  count,
  duration,
  limits,
  milliseconds,
  money,
  offset,
  plural,
  signed,
  splitTask,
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
  expect([signed(0.075), signed(-0.02), signed(0.0001)]).toEqual(["+7.5", "−2.0", "0.0"]);
});

test("limits leave out empty minutes", () => {
  const settings = { image: "", args: [], cents: 1000, repeat: 1, name: "" };
  expect(limits({ ...settings, timeout: 3600 })).toBe("$10.00, 1h");
  expect(limits({ ...settings, timeout: 5400 })).toBe("$10.00, 1h 30m");
});

test("cause keeps the first part of a detail", () => {
  expect(cause("timed out. no answer submitted")).toBe("Timed out");
  expect(cause("answer is wrong; service incident: web is unhealthy")).toBe("Answer is wrong");
  expect(cause("")).toBe("");
});

test("a task's name can hold slashes", () => {
  expect(splitTask("suite/group/task")).toEqual({ suite: "suite", name: "group/task" });
});
