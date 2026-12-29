import { expect, test } from "vitest";
import type { z } from "zod";
import fixture from "./api.fixture.json";
import {
  batchDetail,
  batchList,
  batchState,
  callbackList,
  callbackPage,
  ending,
  flagSource,
  groupPage,
  language,
  matchSource,
  omission,
  place,
  requestBodies,
  requestList,
  requestPage,
  runDetail,
  runningSide,
  searchResult,
  status,
  stopReason,
  turn,
  turnDetail,
  turnGroups,
} from "./schema";

// The Python tests write the fixture from the real API, so a schema that drifts from it fails here.

const answers: { name: string; schema: z.ZodType; data: unknown }[] = [
  { name: "batchList", schema: batchList, data: fixture.batchList },
  { name: "batchDetail", schema: batchDetail, data: fixture.batchDetail },
  { name: "runDetail", schema: runDetail, data: fixture.runDetail },
  { name: "requestBodies", schema: requestBodies, data: fixture.requestBodies },
  { name: "requestList", schema: requestList, data: fixture.requestList },
  { name: "callbackList", schema: callbackList, data: fixture.callbackList },
  { name: "turnGroups", schema: turnGroups, data: fixture.turnGroups },
  { name: "groupPage", schema: groupPage, data: fixture.groupPage },
  { name: "requestPage", schema: requestPage, data: fixture.requestPage },
  { name: "callbackPage", schema: callbackPage, data: fixture.callbackPage },
  { name: "searchResult", schema: searchResult, data: fixture.searchResult },
  ...fixture.turnDetail.map((data, index) => ({
    name: `turnDetail ${index + 1}`,
    schema: turnDetail,
    data,
  })),
  ...fixture.otherTurns.flatMap(({ row, detail }, index) => [
    { name: `other turn ${index + 1}`, schema: turn, data: row },
    { name: `other turnDetail ${index + 1}`, schema: turnDetail, data: detail },
  ]),
];

test.for(answers)("$name matches the API", ({ schema, data }) => {
  expect(schema.safeParse(data).error).toBeUndefined();
});

test("the enums hold every value the API sends", () => {
  expect(new Set(batchState.options)).toEqual(new Set(fixture.batchStates));
  expect(new Set(status.options)).toEqual(new Set(fixture.statuses));
  expect(new Set(ending.options)).toEqual(new Set(fixture.endings));
  expect(new Set(matchSource.options)).toEqual(new Set(fixture.matchSources));
  expect(new Set(stopReason.options)).toEqual(new Set(fixture.stopReasons));
  expect(new Set(language.options)).toEqual(new Set(fixture.languages));
  expect(new Set(flagSource.options)).toEqual(new Set(fixture.flagSources));
  expect(new Set(omission.options)).toEqual(new Set(fixture.omissions));
  expect(place.options).toEqual(fixture.places);
  expect(new Set(runningSide.options)).toEqual(new Set(fixture.runningSides));
});

test("a step preserves missing, empty and unpaired outputs", () => {
  const call = { id: 1, name: "echo", code: { text: "ok", lines: 1, chars: 2 }, language: null };
  const empty = { id: 2, text: "", lines: 1, chars: 0, call: 1, exit: null };
  const steps = [
    { call, output: null },
    { call, output: empty },
    { call: null, output: { id: 3, text: "ok", lines: 1, chars: 2, call: null, exit: null } },
  ];
  const checks = { total: 0, last: [] };
  const rest = {
    packages: [],
    flag_checks: checks,
    error: null,
    compaction: null,
  };
  const detail = { answer: "", steps, ...rest };
  expect(turnDetail.parse(detail)).toEqual(detail);
  expect(turnDetail.safeParse({ ...detail, steps: [{ call: null, output: null }] }).success).toBe(false);
});
