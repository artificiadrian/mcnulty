import { expect, test } from "vitest";
import { findOutages } from "./outages";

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
