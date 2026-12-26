import { expect, test } from "vitest";
import { compactions, contextChange } from "./compactions";
import { makeTurn } from "./made-up";

const compacted = makeTurn(2, { input_tokens: 66_000, compaction: { kept: 4 } });

test("a compaction names the context before it and at the next reply", () => {
  const turns = [makeTurn(1, { input_tokens: 60_000 }), compacted, makeTurn(3, { input_tokens: 11_000 })];
  expect(compactions(turns)).toEqual([{ turn: 2, before: 66_000, after: 11_000, kept: 4 }]);
});

test("a failed or pending call does not count as the new context", () => {
  const failed = makeTurn(3, { failure: { status: 502, message: "closed" } });
  const pending = makeTurn(4, { replied: null });
  expect(compactions([compacted, failed, pending])[0]?.after).toBeNull();
  expect(compactions([compacted, failed, makeTurn(4, { input_tokens: 9000 })])[0]?.after).toBe(9000);
});

test("contextChange names only the sizes it knows", () => {
  expect(contextChange({ before: 66_000, after: 11_000 })).toBe("66K → 11K");
  expect(contextChange({ before: 66_000, after: null })).toBe("66K");
  expect(contextChange({ before: 66_000, after: 0 })).toBe("66K");
  expect(contextChange({ before: 0, after: 11_000 })).toBe("Unknown → 11K");
  expect(contextChange({ before: 0, after: null })).toBeNull();
});
