import { expect, test } from "vitest";
import { ending as endingNames, stopReason } from "#lib/api/schema.ts";
import { endings } from "#lib/outcome/status.ts";
import { headline } from "./headline";

const failed = { status: "fail", ending: "reply", has_flag: true, stop_reason: null } as const;

test("the header says what ended a run, unless its status says enough", () => {
  expect(headline(failed)).toMatchObject({ words: "Agent finished, no flag", reported: null });
  expect(headline({ ...failed, has_flag: false })?.words).toBe("Agent finished");
  expect(headline({ ...failed, status: "error", ending: "time" })?.words).toBe("Out of time");
  expect(headline({ ...failed, status: "error" })).toBeNull();
  expect(headline({ ...failed, status: "error", ending: "stopped" })).toBeNull();
  expect(headline({ ...failed, status: "pass", ending: "time" })).toBeNull();
  expect(headline({ ...failed, status: "running", ending: null })).toBeNull();
});

test("a clean stop takes the reason that the harness reported", () => {
  const words = (stop_reason: (typeof stopReason.options)[number] | null) =>
    headline({ ...failed, ending: "stopped", stop_reason });
  expect(words(null)).toEqual({ words: "Stopped", hint: endings.stopped.hint, reported: null });
  expect(words("turn_limit")).toMatchObject({ words: "Turn limit", reported: null });
  expect(words("completed")).toMatchObject({ words: "Agent finished, no flag", reported: null });
  expect(stopReason.options.map((reason) => words(reason)?.reported)).toEqual(
    stopReason.options.map(() => null),
  );
});

test("what Bench saw comes first, beside a reported reason that disagrees", () => {
  const reported = (ending: (typeof endingNames.options)[number]) =>
    stopReason.options.filter((stop_reason) => {
      const line = headline({ ...failed, ending, stop_reason });
      if (ending !== "reply") expect(line?.words).toBe(endings[ending].word);
      return line?.reported === null;
    });
  expect(reported("reply")).toEqual(["completed"]);
  expect(reported("time")).toEqual(["time_limit", "cancelled"]);
  expect(reported("budget")).toEqual(["cost_limit", "error"]);
  expect(reported("model")).toEqual(["error"]);
  expect(reported("harness")).toEqual(["error"]);
  expect(headline({ ...failed, stop_reason: "refusal" })).toMatchObject({
    words: "Agent finished, no flag",
    reported: "Model refusal",
  });
});
