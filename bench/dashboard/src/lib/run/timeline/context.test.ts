import { expect, test } from "vitest";
import { makeTurn } from "#lib/run/made-up.ts";
import { contextChange, contextPath } from "./context";

test("contextChange names only the sizes it knows", () => {
  expect(contextChange({ before: 66_000, after: 11_000 })).toBe("66K → 11K");
  expect(contextChange({ before: 66_000, after: null })).toBe("66K");
  expect(contextChange({ before: 66_000, after: 0 })).toBe("66K");
  expect(contextChange({ before: 0, after: 11_000 })).toBe("Unknown → 11K");
  expect(contextChange({ before: 0, after: null })).toBeNull();
});

const lane = { top: 50, height: 11 };

test("contextPath steps up with each turn and down after a compaction", () => {
  const turns = [10_000, 20_000, 5000].map((tokens, index) => makeTurn(index + 1, { input_tokens: tokens }));
  expect(contextPath(turns, 45_000, 10_000, 0.001, lane)).toBe(
    "M0.00 55.5H10.00L10.00 50.5H20.00L20.00 58.5H35.00",
  );
});

test("contextPath breaks off at turns without a token count", () => {
  const turns = [10_000, 0, 10_000, 0].map((tokens, index) => makeTurn(index + 1, { input_tokens: tokens }));
  expect(contextPath(turns, 60_000, 10_000, 0.001, lane)).toBe("M0.00 50.5H10.00M20.00 50.5H30.00");
  expect(contextPath([makeTurn(1)], 60_000, 10_000, 0.001, lane)).toBe("");
});

test("contextPath ends at a compaction that no turn follows yet", () => {
  const compacted = makeTurn(1, { input_tokens: 10_000, compaction: { kept: 2 } });
  expect(contextPath([compacted], 60_000, 10_000, 0.001, lane)).toBe("M0.00 50.5H4.00");
});
