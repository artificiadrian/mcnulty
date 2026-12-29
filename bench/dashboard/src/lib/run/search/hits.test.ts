import { expect, test } from "vitest";
import type { Hit } from "#lib/api/schema.ts";
import { hitCount, shortExcerpt, summary } from "./hits";

const excerpt = { before: "", match: "a", after: "" };

test("a hit counts what holds the text only when there is more than one", () => {
  expect(hitCount({ place: "request", count: 1 })).toBe("");
  expect(hitCount({ place: "request", count: 2999 })).toBe("2,999 requests");
  expect(hitCount({ place: "thought", count: 2 })).toBe("2 messages");
});

test("an excerpt keeps its match near the start and on one line", () => {
  const long = { before: `${"x".repeat(80)}\n  id = `, match: "a\nb", after: "\n\nend" };
  expect(shortExcerpt(long)).toEqual({ before: `…${"x".repeat(18)} id = `, match: "a b", after: " end" });
  expect(shortExcerpt({ ...excerpt, before: "short " }).before).toBe("short ");
});

test("the summary counts each turn once", () => {
  const hits: Hit[] = [1, 1, 4].map((turn) => ({ turn, place: "code", count: 1, id: turn, excerpt }));
  expect(summary(hits)).toBe("Found in 2 turns");
  expect(summary([])).toBe("No matches");
});
