import { expect, test } from "vitest";
import type { z } from "zod";
import fixture from "./api.fixture.json";
import {
  batchDetail,
  batchList,
  batchState,
  ending,
  flagSource,
  language,
  matchSource,
  requestBodies,
  runDetail,
  runningSide,
  status,
  stopReason,
  turnDetail,
} from "./schema";
import { stripColumns } from "../batch/strip";

// The Python tests write the fixture from the real API, so a schema that drifts from it fails here.

const answers: { name: string; schema: z.ZodType; data: unknown }[] = [
  { name: "batchList", schema: batchList, data: fixture.batchList },
  { name: "batchDetail", schema: batchDetail, data: fixture.batchDetail },
  { name: "runDetail", schema: runDetail, data: fixture.runDetail },
  { name: "requestBodies", schema: requestBodies, data: fixture.requestBodies },
  ...fixture.turnDetail.map((data, index) => ({
    name: `turnDetail ${index + 1}`,
    schema: turnDetail,
    data,
  })),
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
  expect(new Set(runningSide.options)).toEqual(new Set(fixture.runningSides));
});

test("the strip has room for every part the API sends", () => {
  expect(stripColumns).toBe(fixture.stripColumns);
});

test("a step preserves missing, empty and unpaired outputs", () => {
  const call = { name: "echo", code: { text: "ok", lines: 1, chars: 2 }, language: null };
  const empty = { text: "", lines: 1, chars: 0 };
  const steps = [
    { call, output: null },
    { call, output: empty },
    { call: null, output: { text: "ok", lines: 1, chars: 2 } },
  ];
  const turn = { answer: "", chart: { size: 1, bars: [] }, requests: [], packages: [], steps };
  expect(turnDetail.parse(turn)).toEqual(turn);
  expect(turnDetail.safeParse({ ...turn, steps: [{ call: null, output: null }] }).success).toBe(false);
});
