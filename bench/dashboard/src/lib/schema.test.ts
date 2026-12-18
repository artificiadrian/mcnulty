import { expect, test } from "vitest";
import type { z } from "zod";
import fixture from "./api.fixture.json";
import { batchDetail, batchList, ending, requestBodies, runDetail, status, turnDetail } from "./schema";

// The Python tests write the fixture from the real API, so a schema that drifts from it fails here.

const answers: { name: string; schema: z.ZodType; data: unknown }[] = [
  { name: "batchList", schema: batchList, data: fixture.batchList },
  { name: "batchDetail", schema: batchDetail, data: fixture.batchDetail },
  { name: "runDetail", schema: runDetail, data: fixture.runDetail },
  { name: "requestBodies", schema: requestBodies, data: fixture.requestBodies },
  ...fixture.turnDetail.map((data) => ({
    name: `turnDetail ${data.facts.number}`,
    schema: turnDetail,
    data,
  })),
];

test.for(answers)("$name matches the API", ({ schema, data }) => {
  expect(schema.safeParse(data).error).toBeUndefined();
});

test("the enums hold every value the API sends", () => {
  expect(new Set(status.options)).toEqual(new Set(fixture.statuses));
  expect(new Set(ending.options)).toEqual(new Set(fixture.endings));
});
