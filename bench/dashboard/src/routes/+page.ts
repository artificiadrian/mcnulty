import { askBatches, paths } from "#lib/api/client.ts";
import type { PageLoad } from "./$types";

export const load: PageLoad = async ({ fetch, parent }) => {
  // The layout keeps the header on a failed request. Distinguish that case from an empty list.
  const { batches } = await parent();
  if (!batches.length) return { batches: await askBatches(fetch, paths.batches) };
  return { batches };
};
