import { askRun, paths } from "#lib/api.ts";
import type { LayoutLoad } from "./$types";

export const load: LayoutLoad = async ({ fetch, params }) => {
  const address = paths.run(params);
  return { run: await askRun(fetch, address), address };
};
