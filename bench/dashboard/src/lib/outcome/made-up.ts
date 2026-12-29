import fixture from "#lib/api/api.fixture.json";
import { batchDetail, type BatchRun, type Run, type Status } from "#lib/api/schema.ts";

const [sample] = batchDetail.parse(fixture.batchDetail).runs;
if (!sample?.read) throw new Error("The fixture holds a run with facts");

/** The fixture fills in the fields that no test here is about. */
const plain: Run = {
  ...sample,
  seconds: 10,
  usd: 0.1,
  spent: 0.1,
  turns: 4,
  started: 0,
  requests: 0,
  server_errors: 0,
  observation: null,
  grade: null,
  ending: null,
  stop_reason: null,
  incidents: [],
  strip: [],
};

export function makeRun(task: string, attempt: number, status: Status, facts: Partial<Run> = {}): Run {
  return { ...plain, task, attempt, status, ...facts };
}

/** A run whose timeline the server still reads. */
export function makeUnread(
  task: string,
  attempt: number,
  status: Status,
  row: { reason?: string } = {},
): BatchRun {
  const [first] = fixture.batchDetail.runs;
  const runs = [{ ...first, task, attempt, status, facts: null, ...row }];
  const [run] = batchDetail.parse({ ...fixture.batchDetail, runs }).runs;
  if (!run) throw new Error("The batch holds the run");
  return run;
}

export const down = { time: 0, service: "web", text: "is unhealthy", bad: true, turn: 1 };

export const runs = [
  makeRun("s/solved", 1, "pass", { submission: "incorrect" }),
  makeRun("s/failed", 1, "fail", {
    reason: "timed out",
    detail: "no answer submitted",
    turns: 10,
    ending: "time",
    timed_out: true,
    longest_repeat: { first: 2, last: 9 },
  }),
  makeRun("s/mixed", 1, "pass"),
  makeRun("s/error", 1, "error", { reason: "harness exited with code 1", detail: "no answer submitted" }),
  makeRun("s/waiting", 1, "waiting"),
  makeRun("s/solved", 2, "pass"),
  makeRun("s/failed", 2, "fail", {
    reason: "timed out",
    detail: "answer is wrong",
    turns: 20,
    ending: "time",
    timed_out: true,
    incidents: [down],
  }),
  makeRun("s/mixed", 2, "fail", {
    reason: "answer is wrong",
    ending: "reply",
    grade: "fail",
    submission: "incorrect",
  }),
];
