import { invalidate } from "$app/navigation";
import { untrack } from "svelte";
import { repeat } from "./repeat";

/** Load the data from `address` again and again while the tab is in view, `pause` milliseconds after each answer. */
export function poll(address: () => string, pause: () => number) {
  const path = $derived(address());

  $effect(() => {
    const [pathname] = path.split("?");
    return repeat(
      // A question for changes only adds its version to the address.
      () => invalidate((url) => url.pathname === pathname),
      () => untrack(pause),
    );
  });
}
