import { expect, test } from "vitest";
import fixture from "#lib/api/api.fixture.json";
import { batchList } from "#lib/api/schema.ts";
import { outcomeSegments } from "#lib/outcome/segments.ts";
import { experimentLabel, outcomeText, taskCount } from "./experiments";

const [score] = batchList.parse(fixture.batchList).flatMap((batch) => batch.scores);
if (!score) throw new Error("The fixture holds a suite");
const settings = {
  image: "mcnulty:local",
  args: [],
  cents: 50,
  timeout: 1800,
  repeat: 2,
  runtime: null,
  versions: [],
  revisions: [],
  name: "Shorter prompt",
};

test("a row is called by its name, else its image, else its batch", () => {
  const name = "20261218-081500-120000";
  expect(experimentLabel({ name, settings })).toBe("Shorter prompt");
  expect(experimentLabel({ name, settings: { ...settings, name: "" } })).toBe("mcnulty:local");
  expect(experimentLabel({ name, settings: null })).toBe(name);
});

test("the tasks of all suites count together", () => {
  expect(taskCount({ scores: [] })).toBe(0);
  expect(
    taskCount({
      scores: [
        { ...score, tasks: 3 },
        { ...score, tasks: 4 },
      ],
    }),
  ).toBe(7);
});

test("the outcomes in words follow the bar and leave out empty ones", () => {
  expect(outcomeText(outcomeSegments({ fail: 2, pass: 1200, error: 0 }))).toBe("1,200 Solved · 2 Failed");
  expect(outcomeText([])).toBe("");
});
