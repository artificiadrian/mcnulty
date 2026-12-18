import { askBatches, paths } from "#lib/api/client.ts";
import type { LayoutLoad } from "./$types";

export const ssr = false;

export const load: LayoutLoad = async ({ fetch }) => {
  // An error here would take the top bar away. The pages ask too, and they report it.
  return { batches: await askBatches(fetch, paths.batches).catch(() => []) };
};
