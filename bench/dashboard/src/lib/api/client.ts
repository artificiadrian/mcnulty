import { error } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import type { z } from "zod";
import { SvelteMap } from "svelte/reactivity";
import { batchDetail, batchList, requestBodies, runDetail, turnDetail } from "./schema";

interface RunName {
  batch: string;
  task: string;
  attempt: number;
}

/** Up to `limit` requests of a turn, from position `first` on. */
export interface RequestPage {
  first: number;
  limit: number;
  errorsOnly: boolean;
}

/** How many requests a turn shows before the reader asks for more. */
export const previewRows = 5;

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
  detail: (turn: string, revision: string, index?: number) => {
    const path = index === undefined ? turn : `${turn}/requests/${index}`;
    return `${path}?${new URLSearchParams({ revision })}`;
  },
  /** A turn with one page of its requests. */
  page: (turn: string, revision: string, { first, limit, errorsOnly }: RequestPage) =>
    `${paths.detail(turn, revision)}&first=${first}&limit=${limit}&errors=${errorsOnly}`,
};

const remembered = 50;

/**
 * A question to the server that remembers its answers. While the server is away, the page keeps the last one.
 * An answer that did not change stays the same object, so a page that asks every second draws only news.
 */
function question<T>(schema: z.ZodType<T>, missing: string) {
  const answers = new SvelteMap<string, { text: string; data: T; answered: number; message: string }>();

  async function ask(fetch: typeof globalThis.fetch, address: string) {
    const response = await fetch(address).catch(() => null);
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
      data = parsed.data;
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

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

export const askBatches = question(batchList, "Batch list not found");
export const askBatch = question(batchDetail, "Batch not found");
export const askRun = question(runDetail, "Run not found");
export const askTurn = question(turnDetail, "Turn not found");
export const askRequest = question(requestBodies, "Request not found");
