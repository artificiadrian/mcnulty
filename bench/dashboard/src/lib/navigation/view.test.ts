import { expect, test } from "vitest";
import { changesView, formatView, noTurn, readView } from "./view";

const read = (text: string) => readView(new URLSearchParams(text));

test("the loading line follows view changes, including tabs on the same path", () => {
  const url = (path: string) => new URL(path, "http://localhost");
  expect(changesView(url("/a"), url("/a?section=compare"))).toBe(true);
  expect(changesView(url("/a?against=b&section=results"), url("/a?against=b"))).toBe(true);
  expect(changesView(url("/a?against=b"), url("/a?against=c"))).toBe(true);
  expect(changesView(url("/a"), url("/b"))).toBe(true);
  expect(changesView(url("/a/task/1"), url("/a/task/1?panel=output"))).toBe(true);
  expect(changesView(url("/a/task/1"), url("/a/task/1?turn=4"))).toBe(false);
  expect(changesView(url("/a"), url("/a?filter=error&query=foo&sort=task"))).toBe(false);
});

test("a view without choices has no query string", () => {
  expect(formatView(read(""))).toBe("");
});

test("an address brings every choice back", () => {
  const view = {
    section: "compare",
    issue: null,
    panel: "output",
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

test("a link back to the batch drops run controls but retains the error selection", () => {
  const view = read("section=errors&issue=b%2F2&panel=details&show=trouble&turn=2");
  expect(formatView({ ...view, ...noTurn })).toBe("?section=errors&issue=b%2F2");
  expect(read("panel=invalid").panel).toBeNull();
});

test("each sort starts in its own direction", () => {
  expect(read("sort=task").direction).toBe("up");
  expect(read("sort=cost").direction).toBe("down");
});

test("removing a comparison clears its hidden choices and keeps search", () => {
  const view = read("against=b&filter=worse&query=web&sort=change");
  expect(formatView({ ...view, section: "results", against: null })).toBe("?query=web");
  expect(formatView({ ...view, against: "replacement" })).toBe(
    "?against=replacement&filter=worse&query=web&sort=change",
  );
  expect(read("filter=better&sort=change")).toEqual(read(""));
  expect(formatView(read("filter=failed&query=web&sort=cost"))).toBe("?filter=failed&query=web&sort=cost");
});

test("comparison is explicit and a return to results remembers the baseline", () => {
  const compared = read("against=b&filter=worse&sort=change");
  expect(compared.section).toBe("compare");
  const results = read(formatView({ ...compared, section: "results" }));
  expect(results).toEqual({ ...read(""), against: "b" });
  expect(read("section=compare").section).toBe("compare");
  expect(read("section=typo&against=b")).toEqual(read("against=b"));
});

test("error drill-down survives an attempt link and clears when leaving Errors", () => {
  const error = read("section=errors&issue=sample%2Ftask%2F2");
  expect(read(formatView({ ...error, turn: 3 }))).toEqual({ ...error, turn: 3 });
  expect(formatView({ ...error, section: "results" })).toBe("");
});
