import { expect, test } from "vitest";
import { measured } from "./status";

test("a count without a timeline is unknown only once the run ended", () => {
  expect(measured({ started: null, status: "fail" }, 0)).toBe("Unknown");
  expect(measured({ started: null, status: "waiting" }, 0)).toBe("Pending");
  expect(measured({ started: 0, status: "running" }, 0)).toBe("0");
  expect(measured({ started: null, status: "fail" }, 1200)).toBe("1,200");
});
