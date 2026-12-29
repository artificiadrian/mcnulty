import { expect, test } from "vitest";
import type { ManyAnswers, RequestGroup } from "#lib/api/schema.ts";
import { sizeRange } from "#lib/run/turn/group.ts";
import { answersNote, hiddenGroups, rareRows, rowKey, withErrors } from "./groups";
import { OpenedGroups } from "./opened.svelte";

const shared = {
  method: "GET",
  host: "web",
  path: "/a",
  status: 200,
  count: 1,
  first: 0,
  ms: 1,
  received: { smallest: 1, largest: 1 },
};

function group(id: number, facts: Partial<RequestGroup> = {}): RequestGroup {
  return { ...shared, kind: "group", id, url: null, type: "", alike: true, samples: [], ...facts };
}

function many(id: number, facts: Partial<ManyAnswers> = {}): ManyAnswers {
  return { ...shared, kind: "many", id, answers: 30, compared: true, ...facts };
}

test("a row is rare only beside a far larger one with the same address", () => {
  const usual = group(1, { status: 401, count: 2999 });
  const odd = group(2);
  const rows = [usual, odd, group(3, { path: "/b" }), group(4, { status: 500, count: 400 })];
  expect(rareRows(rows)).toEqual(new Set([rowKey(odd)]));
  expect(rareRows([group(1), group(2)])).toEqual(new Set());
});

test("an opened group is found in the row that took it in", () => {
  const opened = [group(1), group(2, { path: "/b" }), group(3, { status: 404 }), group(4)];
  const rows = [many(1), many(9, { path: null }), group(4, { count: 9 })];
  // The path's own row comes before the one for all paths, and a group with a row of its own is not inside.
  expect(hiddenGroups(rows, opened)).toEqual(
    new Map([
      [rowKey(rows[0] ?? many(1)), ["1"]],
      [rowKey(rows[1] ?? many(1)), ["2"]],
    ]),
  );
});

test("an opened group stays open when its row joins others and when it leaves them", () => {
  let rows = [group(1), group(2)];
  const opened = new OpenedGroups(() => rows);
  opened.toggle(group(1));
  expect([opened.has(group(1)), opened.has(group(2))]).toEqual([true, false]);

  const later = new OpenedGroups(() => [many(1)]);
  later.toggle(group(1));
  expect([later.has(many(1)), later.has(group(1))]).toEqual([true, true]);
  // An earlier request arrived late, so the row has another first group.
  expect(later.has(many(7))).toBe(true);
  later.toggle(many(1));
  expect([later.has(many(1)), later.has(group(1))]).toEqual([false, false]);

  rows = [group(1, { count: 9 })];
  expect(opened.has(group(1, { count: 9 }))).toBe(true);
});

test("a row says how far its answers differ, and when the number is only a lower bound", () => {
  expect(answersNote(group(1))).toBeUndefined();
  expect(answersNote(group(1, { alike: false }))).toBe("answers not compared");
  expect(answersNote(many(1, { answers: 9812 }))).toBe("9,812 different answers");
  expect(answersNote(many(1, { answers: 9812, compared: false }))).toBe("at least 9,812 different answers");
  expect(answersNote(many(1, { answers: 0, compared: false }))).toBe("answers not compared");
});

test("the errors filter keeps whole rows from 400 on", () => {
  const rows = [200, 302, 399, 400, 404, 500].map((status, id) => group(id, { status }));
  expect(withErrors(rows).map(({ status }) => status)).toEqual([400, 404, 500]);
});

test("a range of sizes names both ends only when they differ", () => {
  expect(sizeRange({ smallest: 0, largest: 0 })).toBe("");
  expect(sizeRange({ smallest: 812, largest: 812 })).toBe("812 B");
  expect(sizeRange({ smallest: 1210, largest: 1212 })).toBe("1.2 KB");
  expect(sizeRange({ smallest: 0, largest: 3400 })).toBe("0 B–3.4 KB");
});
