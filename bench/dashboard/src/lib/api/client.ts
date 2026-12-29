import { error } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import type { z } from "zod";
import { untrack } from "svelte";
import { SvelteMap } from "svelte/reactivity";
import {
  batchDetail,
  batchList,
  callbackList,
  callbackPage,
  groupPage,
  requestBodies,
  requestList,
  requestPage,
  runDetail,
  searchResult,
  turnDetail,
  turnGroups,
  type RunDetail,
} from "./schema";

interface RunName {
  batch: string;
  task: string;
  attempt: number;
}

/** The rows of a list from position `first` on, or those around the row with the id `at`. */
export type Part = { first: number; at?: never } | { at: number; first?: never };

/** How many rows a part of a list has. */
export const partRows = 100;

const root = resolve("api/batches");

/** The server's addresses. */
export const paths = {
  batches: root,
  batch: (batch: string, against: string | null) => {
    const query = against ? `?${new URLSearchParams({ against })}` : "";
    return `${root}/${encodeURIComponent(batch)}${query}`;
  },
  run: ({ batch, task, attempt }: RunName) =>
    `${root}/${encodeURIComponent(batch)}/runs/${task.split("/").map(encodeURIComponent).join("/")}/${attempt}`,
  turn: (run: RunName, turn: number) => `${paths.run(run)}/turns/${turn}`,
  /** What `part` of a turn holds, such as `/groups`, or without one its code and output. */
  detail: (turn: string, revision: string, part: "" | `/${string}` = "") =>
    `${turn}${part}?${new URLSearchParams({ revision })}`,
  /** The rows of `list` in a turn, such as `/requests`. */
  part: (turn: string, revision: string, list: `/${string}`, { first, at }: Part, errorsOnly = false) => {
    const start = at === undefined ? `first=${first}` : `at=${at}`;
    return `${paths.detail(turn, revision, list)}&${start}&limit=${partRows}${errorsOnly ? "&errors=true" : ""}`;
  },
  search: (run: string, text: string) => `${run}/search?${new URLSearchParams({ text })}`,
};

const remembered = 50;

/** How a question asks only for what changed since its last answer. */
interface Changes<T> {
  version: (answer: T) => string | null;
  join: (before: T, news: T) => T;
}

/**
 * A question to the server that remembers its answers. While the server is away, the page keeps the last one.
 * An answer that did not change stays the same object, so a page that asks every second draws only news.
 */
function question<T>(schema: z.ZodType<T>, missing: string, changes?: Changes<T>) {
  const answers = new SvelteMap<string, { text: string; data: T; answered: number; message: string }>();

  async function ask(fetch: typeof globalThis.fetch, address: string) {
    // An effect that asks must not depend on the answer, or each one would make it ask again.
    const known = untrack(() => answers.get(address));
    const since = known && changes?.version(known.data);
    const url = since ? `${address}?${new URLSearchParams({ since })}` : address;
    const response = await fetch(url).catch(() => null);
    if (response?.status === 404 || response?.status === 409) {
      answers.delete(address);
      error(response.status, response.status === 404 ? missing : "Turn changed");
    }
    const text = response?.ok ? await response.text().catch(() => null) : null;
    const before = answers.get(address);
    function unavailable(status: 500 | 503, message: string) {
      if (!before) error(status, message);
      answers.set(address, { ...before, message });
      return before.data;
    }
    if (text === null) return unavailable(503, "Bench server not reachable");
    let data: T;
    if (text === before?.text) data = before.data;
    else {
      const parsed = schema.safeParse(parseJson(text));
      if (!parsed.success) return unavailable(500, "Can't read the server's data");
      data = known && changes ? changes.join(known.data, parsed.data) : parsed.data;
    }
    answers.delete(address);
    answers.set(address, { text, data, answered: Date.now(), message: "" });
    for (const oldest of answers.keys()) {
      if (answers.size <= remembered) break;
      answers.delete(oldest);
    }
    return data;
  }

  ask.stale = (address: string) => {
    const answer = answers.get(address);
    return answer?.message ? { message: answer.message, answered: answer.answered } : null;
  };
  return ask;
}

function replace<T>(before: T[], news: T[], key: (part: T) => number) {
  const parts = new Map([...before, ...news].map((part) => [key(part), part]));
  return [...parts.values()].sort((a, b) => key(a) - key(b));
}

/** The run with what changed since `before`. */
export function joinRun(before: RunDetail, news: RunDetail): RunDetail {
  if (news.whole) return news;
  return {
    ...news,
    timeline: replace(before.timeline, news.timeline, (turn) => turn.number),
    traffic: replace(before.traffic, news.traffic, (slice) => slice.time),
  };
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

export const askBatches = question(batchList, "Batch list not found");
export const askBatch = question(batchDetail, "Batch not found");
export const askRun = question(runDetail, "Run not found", {
  version: (run) => run.version,
  join: joinRun,
});
export const askTurn = question(turnDetail, "Turn not found");
export const askRequest = question(requestBodies, "Request not found");
export const askRequests = question(requestList, "Requests not found");
export const askCallbacks = question(callbackList, "Callbacks not found");
export const askGroups = question(turnGroups, "Turn not found");
export const askGroup = question(requestPage, "Group not found");
export const askManyAnswers = question(groupPage, "Group not found");
export const askCallbackGroup = question(callbackPage, "Group not found");
export const askSearch = question(searchResult, "Run not found");
