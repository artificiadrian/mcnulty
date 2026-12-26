import { expect, test } from "vitest";
import { contextChange } from "./context";

test("contextChange names only the sizes it knows", () => {
  expect(contextChange({ before: 66_000, after: 11_000 })).toBe("66K → 11K");
  expect(contextChange({ before: 66_000, after: null })).toBe("66K");
  expect(contextChange({ before: 66_000, after: 0 })).toBe("66K");
  expect(contextChange({ before: 0, after: 11_000 })).toBe("Unknown → 11K");
  expect(contextChange({ before: 0, after: null })).toBeNull();
});
