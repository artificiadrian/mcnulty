import { askBatch, paths } from "#lib/api/client.ts";
import type { PageLoad } from "./$types";

export const load: PageLoad = async ({ fetch, params, url }) => {
  const address = paths.batch(params.batch, url.searchParams.get("against"));
  return { batch: await askBatch(fetch, address), address };
};
