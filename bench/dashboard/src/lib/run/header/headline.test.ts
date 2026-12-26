import { expect, test } from "vitest";
import { endings } from "#lib/outcome/status.ts";
import { headline } from "./headline";

test("the header says what ended a run, unless its status says enough", () => {
  expect(headline({ status: "fail", ending: "reply" })).toBe(endings.reply);
  expect(headline({ status: "error", ending: "time" })).toBe(endings.time);
  expect(headline({ status: "error", ending: "reply" })).toBeNull();
  expect(headline({ status: "error", ending: "stopped" })).toBeNull();
  expect(headline({ status: "pass", ending: "time" })).toBeNull();
  expect(headline({ status: "running", ending: null })).toBeNull();
});
