import { askBatches, paths } from "#lib/api/client.ts";
import { redirect } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import type { PageLoad } from "./$types";

export const load: PageLoad = async ({ fetch }) => {
  const [newest] = await askBatches(fetch, paths.batches);
  if (newest) redirect(307, resolve("/[batch]", { batch: newest.name }));
};
