import { expect, test } from "vitest";
import { splitTask } from "./task";

test("a task's name can hold slashes", () => {
  expect(splitTask("suite/group/task")).toEqual({ suite: "suite", name: "group/task" });
});
