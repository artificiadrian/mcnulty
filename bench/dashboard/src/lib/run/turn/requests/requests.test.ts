import { expect, test } from "vitest";
import { countRequests, serverErrors } from "#lib/run/turns.ts";
import { requestKind } from "./requests";

test("status classes separate refused and failed requests", () => {
  expect([200, 404, 499, 302, 500, 503].map(requestKind)).toEqual([
    "calm",
    "refused",
    "refused",
    "calm",
    "failed",
    "failed",
  ]);
  const statuses = { "2xx": 3, "4xx": 2, "5xx": 1 };
  expect([0, 4, 5].map((lowest) => countRequests(statuses, lowest))).toEqual([6, 3, 1]);
  expect(serverErrors({ statuses })).toBe(1);
  expect(countRequests({})).toBe(0);
});
