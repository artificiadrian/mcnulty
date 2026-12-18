import { error } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import type { z } from "zod";
import { connection } from "./connection.svelte";
import { batchDetail, batchList, requestBodies, runDetail, turnDetail } from "./schema";

interface RunName {
  batch: string;
  task: string;
  attempt: number;
}

const root = resolve("api/batches");

/** The server's addresses. */
export const paths = {
  batches: root,
  batch: (batch: string) => `${root}/${encodeURIComponent(batch)}`,
  run: ({ batch, task, attempt }: RunName) =>
    `${root}/${encodeURIComponent(batch)}/runs/${task.split("/").map(encodeURIComponent).join("/")}/${attempt}`,
  turn: (run: RunName, turn: number) => `${paths.run(run)}/turns/${turn}`,
  request: (turn: string, index: number) => `${turn}/requests/${index}`,
};

const remembered = 50;

/**
 * A question to the server that remembers its answers. While the server is away, the page keeps the last one.
 * An answer that did not change stays the same object, so a page that asks every second draws only news.
 */
function question<T>(schema: z.ZodType<T>, missing: string) {
  const answers = new Map<string, { text: string; data: T }>();

  return async (fetch: typeof globalThis.fetch, address: string) => {
    const before = answers.get(address);
    const response = await fetch(address).catch(() => null);
    if (response?.status === 404) error(404, missing);
    const text = response?.ok ? await response.text().catch(() => null) : null;
    if (text === null) {
      connection.lost = true;
      if (before) return before.data;
      error(503, "Bench server not reachable");
    }
    connection.lost = false;
    connection.answered = Date.now();
    if (text === before?.text) return before.data;

    const parsed = schema.safeParse(parseJson(text));
    if (!parsed.success) {
      console.error(`${address} sent data in another form`, parsed.error);
      error(500, "Can't read the server's data");
    }
    answers.delete(address);
    answers.set(address, { text, data: parsed.data });
    for (const oldest of answers.keys()) {
      if (answers.size <= remembered) break;
      answers.delete(oldest);
    }
    return parsed.data;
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
export const askRun = question(runDetail, "Run not found");
export const askTurn = question(turnDetail, "Turn not found");
export const askRequest = question(requestBodies, "Request not found");
