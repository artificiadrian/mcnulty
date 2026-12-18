import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { page } from "$app/state";
import { formatView, readView, type View } from "./view";

/** The view in the current address. */
export const here = {
  get view() {
    return readView(page.url.searchParams, page.data.batch?.comparison !== null);
  },
};

/** The query string for a link that keeps the current view except for `change`. */
export function search(change: Partial<View> = {}) {
  return formatView({ ...here.view, ...change });
}

/** Change the view in place: no new entry in the history, no scrolling, and the focus stays. */
export async function setView(change: Partial<View>) {
  const { batch, task, attempt } = page.params;
  if (!batch) return;
  const options = { replace: true, reset: false };
  if (task && attempt) {
    const run = { batch, task, attempt };
    await goto(resolve(`/[batch]/[...task]/[attempt=attempt]${search(change)}`, run), options);
  } else {
    await goto(resolve(`/[batch]${search(change)}`, { batch }), options);
  }
}
