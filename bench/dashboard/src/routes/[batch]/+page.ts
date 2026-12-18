import { askBatch, paths } from "#lib/api.ts";
import type { PageLoad } from "./$types";

export const load: PageLoad = async ({ fetch, params, url }) => {
  const against = url.searchParams.get("against");
  const query = against ? `?${new URLSearchParams({ against })}` : "";
  return { batch: await askBatch(fetch, paths.batch(params.batch) + query) };
};
