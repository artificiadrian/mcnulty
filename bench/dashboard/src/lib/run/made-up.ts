import fixture from "#lib/api/api.fixture.json";
import { runDetail, type RunDetail, type Turn } from "#lib/api/schema.ts";

export function makeTurn(number: number, facts: Partial<Turn> = {}): Turn {
  const asked = number * 10_000;
  return {
    number,
    asked,
    replied: asked + 4000,
    ended: asked + 10_000,
    usd: 0,
    input_tokens: 0,
    output_tokens: 0,
    thought: "",
    failure: null,
    exit: null,
    compaction: null,
    gaps: [],
    first_line: "",
    rejected: false,
    revision: String(number),
    output_count: 1,
    answered: false,
    repeats: null,
    statuses: {},
    callbacks: 0,
    ...facts,
  };
}

/** The fixture fills in the fields that no test here is about. */
const plain: RunDetail = {
  ...runDetail.parse(fixture.runDetail),
  started: 0,
  harness_started: null,
  harness_ended: null,
  observation: null,
  incidents: [],
  strip: [],
  traffic: [],
  timeline: [],
  unplaced_gaps: [],
};

export function makeRun(facts: Partial<RunDetail>): RunDetail {
  return { ...plain, ...facts };
}
