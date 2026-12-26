import { expect, test } from "vitest";
import { find, start } from "#lib/batch/made-up.ts";
import { arrange, endingOf, mainRun, runMatch } from "#lib/batch/tasks.ts";
import { makeRun } from "#lib/outcome/made-up.ts";
import { errorGroups } from "./errors";

test("a harness exit with no model call reads as a startup error, apart from an agent-time crash", () => {
  const reason = "harness exited with code 1";
  const startup = makeRun("s/boot", 1, "error", { ending: "startup", reason });
  const crash = makeRun("s/crash", 1, "error", { ending: "harness", reason });
  expect(endingOf(startup)).toBe("Startup error");
  expect(endingOf(crash)).toBe("Harness exited with code 1");
  const labels = errorGroups([startup, crash])
    .map((group) => group.label)
    .sort();
  expect(labels).toEqual(["Harness exited with code 1", "Startup error"]);
});

test("errors group by cause and search opens the repeat with that error", () => {
  const runs = [
    makeRun("s/test", 1, "error", { reason: "setup failed", detail: "image missing" }),
    makeRun("s/test", 2, "error", { reason: "setup failed", detail: "service missing" }),
    makeRun("s/other", 1, "error"),
  ];
  expect(errorGroups(runs)).toEqual([
    { label: "Setup failed", id: "s/test/1", attempts: runs.slice(0, 2), tasks: 1 },
    { label: "No error detail", id: "s/other/1", attempts: runs.slice(2), tasks: 1 },
  ]);
  const task = { ...find("error"), runs: runs.slice(0, 2) };
  expect(mainRun(task, "error", "service missing")?.attempt).toBe(2);
  expect(runs.filter(runMatch("error", "service missing"))).toEqual([runs[1]]);
  expect(arrange([task], { ...start, filter: "error", query: "image service" })).toEqual([]);
});

test("selecting an error group never uses substring search", () => {
  const runs = [10, 1].map((code, index) =>
    makeRun("s/test", index + 1, "error", { reason: `harness exited with code ${code}` }),
  );
  const group = errorGroups(runs).find((group) => group.label === "Harness exited with code 1");
  expect(group?.attempts).toEqual([runs[1]]);
});

test("an error link still selects its cause after an earlier attempt joins it", () => {
  const runs = [1, 2].map((attempt) => makeRun("s/test", attempt, "error", { reason: "offline" }));
  expect(errorGroups(runs, "s/test/2")[0]?.id).toBe("s/test/2");
  expect(errorGroups(runs, "s/test/3")[0]?.id).toBe("s/test/1");
});
