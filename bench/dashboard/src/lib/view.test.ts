import { expect, test } from "vitest";
import { formatView, readView } from "./view";

const read = (text: string) => readView(new URLSearchParams(text));

test("a view without choices has no query string", () => {
  expect(formatView(read(""))).toBe("");
});

test("an address brings every choice back", () => {
  const view = {
    turn: 12,
    show: "trouble",
    against: "20261218-081500-120000",
    filter: "mixed",
    query: "a/b & c?",
    sort: "cost",
    direction: "up",
  } as const;
  expect(read(formatView(view))).toEqual(view);
});

test("unknown values fall back to the default", () => {
  expect(read("turn=-1&filter=x&sort=toString&direction=left")).toEqual(read(""));
});

test("each sort starts in its own direction", () => {
  expect(read("sort=task").direction).toBe("up");
  expect(read("sort=cost").direction).toBe("down");
});
