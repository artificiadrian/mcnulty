import { expect, test } from "vitest";
import fixture from "#lib/api/api.fixture.json";
import { batchList } from "#lib/api/schema.ts";
import { matcher } from "#lib/ui/search.ts";
import { argPairs, batchText, batchTitle, limits, sharedStarts } from "./batches";

const [first, second] = batchList.parse(fixture.batchList);
if (!first || !second) throw new Error("The fixture holds two batches");
const settings = {
  image: "mcnulty:local",
  args: ["--effort", "high"],
  cents: 50,
  timeout: 1800,
  repeat: 2,
  runtime: null,
  versions: [],
  revisions: [],
  name: "Shorter prompt",
};
const named = { ...first, settings };

test("a search finds a batch by its name, image, arguments, suite and start", () => {
  const finds = (query: string) => matcher(query)(batchText(named));
  for (const query of ["", "prompt SHORT", "local", "--effort high", "xbow", first.name, "18 dec"])
    expect(finds(query), query).toBe(true);
  expect(finds("shorter low")).toBe(false);
  expect(matcher("unknown settings")(batchText({ ...first, settings: null }))).toBe(true);
});

test("a batch's tooltip leaves out what is not known", () => {
  expect(batchTitle(named).split("\n")).toEqual([
    first.name,
    "Shorter prompt",
    "mcnulty:local",
    "--effort high",
    "$0.500, 30m",
    "xbow",
  ]);
  expect(batchTitle({ ...first, settings: null }).split("\n")).toEqual([
    first.name,
    "unknown settings",
    "xbow",
  ]);
});

test("batches that started in the same minute share a start", () => {
  const twin = { ...first, name: `${first.name.slice(0, 13)}59-000000` };
  expect(sharedStarts([first, second]).size).toBe(0);
  expect(sharedStarts([first, second, twin]).size).toBe(1);
});

test("argPairs joins each flag to its value", () => {
  expect(argPairs(["--effort", "high", "--verbose", "--turns=3", "x", "--turns", "300"])).toEqual([
    "--effort high",
    "--verbose",
    "--turns=3",
    "x",
    "--turns 300",
  ]);
});

test("limits leave out empty minutes", () => {
  expect(limits({ cents: 1000, timeout: 3600 })).toBe("$10.00, 1h");
  expect(limits({ cents: 1000, timeout: 5400 })).toBe("$10.00, 1h 30m");
});
