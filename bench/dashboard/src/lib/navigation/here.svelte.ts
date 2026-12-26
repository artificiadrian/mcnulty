import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { page } from "$app/state";
import type { Run } from "#lib/api/schema.ts";
import { formatView, readView, type View } from "./view";

/** The view in the current address. */
export const here = {
  get view() {
    return readView(page.url.searchParams);
  },
};

/** The query string for a link that keeps the current view except for `change`. */
function search(change: Partial<View> = {}) {
  return formatView({ ...here.view, ...change });
}

/** The address of a batch, in the current view except for `change`. */
export function batchPath(batch: string, change?: Partial<View>) {
  return resolve(`/[batch]${search(change)}`, { batch });
}

/** The address of a run, in the current view except for `change`. */
export function runPath(
  batch: string,
  { task, attempt }: Pick<Run, "task" | "attempt">,
  change?: Partial<View>,
) {
  return resolve(`/[batch]/[...task]/[attempt=attempt]${search(change)}`, { batch, task, attempt });
}

/** Change the view in place: no new entry in the history, no scrolling, and the focus stays. */
export async function setView(change: Partial<View>) {
  const { batch, task, attempt } = page.params;
  if (!batch) return;
  const path = task && attempt ? runPath(batch, { task, attempt }, change) : batchPath(batch, change);
  await goto(path, { replace: true, reset: false });
}
