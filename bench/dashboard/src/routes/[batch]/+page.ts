import { askBatch, paths } from "#lib/api/client.ts";
import { readSection } from "#lib/navigation/view.ts";
import type { PageLoad } from "./$types";

export const load: PageLoad = async ({ fetch, params, url }) => {
  const { section, against } = readSection(url.searchParams);
  const address = paths.batch(
    params.batch,
    section === "compare" && against !== params.batch ? against : null,
  );
  return { batch: await askBatch(fetch, address), address };
};
