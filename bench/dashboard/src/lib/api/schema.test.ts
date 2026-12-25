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
  const turn = { answer: "", chart: { size: 1, bars: [] }, requests: [], steps };
  expect(turnDetail.parse(turn)).toEqual(turn);
  expect(turnDetail.safeParse({ ...turn, steps: [{ call: null, output: null }] }).success).toBe(false);
});

test("batch summaries and details keep their own fields", () => {
  expect(batchList.safeParse([{ ...fixture.batchList[0], runs: [] }]).success).toBe(false);
  expect(batchDetail.safeParse({ ...fixture.batchDetail, spending: {} }).success).toBe(false);
});

test("proxy counts are whole numbers", () => {
  const detail = (probes: number | null) => ({
    ...fixture.runDetail,
    run: { ...fixture.runDetail.run, proxy: { capacity: 2, log_unavailable: 1, budget: 0, probes } },
  });
  for (const probes of [0, 3]) expect(runDetail.parse(detail(probes)).proxy?.probes).toBe(probes);
  for (const probes of [null, -1]) expect(runDetail.safeParse(detail(probes)).success).toBe(false);
});

test("experiment counts are nonnegative and use saved outcomes", () => {
  const valid = (counts: Record<string, number>) =>
    batchList.safeParse([{ ...fixture.batchList[0], counts }]).success;
  expect(valid({ pass: 2, fail: 1, error: 1 })).toBe(true);
  expect(valid({ running: 1 })).toBe(false);
  expect(valid({ error: -1 })).toBe(false);
});

test("a request keeps its time and status, and a turn row only counts", () => {
  const turn = fixture.turnDetail[0];
  const row = fixture.runDetail.timeline[0];
  const mark = { time: "2026-12-18T08:00:00+01:00", status: 404, ms: null };
  const detail = (item: unknown) => ({
    ...turn,
    requests: [{ ...turn?.requests[0], mark: item }],
  });
  const expected = { ...mark, time: Date.parse(mark.time) };
  expect(turnDetail.parse(detail(mark)).requests[0]).toMatchObject(expected);
  expect(turnDetail.safeParse(detail({ ...mark, status: -1 })).success).toBe(false);
  const timeline = (statuses: unknown) =>
    runDetail.safeParse({ ...fixture.runDetail, timeline: [{ ...row, statuses }] }).success;
  expect(timeline({ "2xx": 1, "5xx": 2 })).toBe(true);
  expect(timeline({ "404": 1 })).toBe(false);
  expect(timeline({ "4xx": -1 })).toBe(false);
});

test("a request preview cannot expose an internal field or a body", () => {
  const detail = fixture.turnDetail[0];
  const preview = detail?.requests[0];
  for (const extra of [{ internal: 1 }, { received: "text" }, { sent: { ...preview?.sent, body: "text" } }]) {
    expect(turnDetail.safeParse({ ...detail, requests: [{ ...preview, ...extra }] }).success).toBe(false);
  }
  expect(requestBodies.safeParse({ ...fixture.requestBodies, internal: 1 }).success).toBe(false);
});

test("a timeline row must identify its detail revision", () => {
  const row = fixture.runDetail.timeline[0];
  expect(
    runDetail.safeParse({ ...fixture.runDetail, timeline: [{ ...row, revision: undefined }] }).success,
  ).toBe(false);
});
