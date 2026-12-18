import { invalidate } from "$app/navigation";
import { untrack } from "svelte";
import { connection } from "./connection.svelte";

/** Load the data from `address` again and again, `pause` milliseconds after each answer. */
export function poll(address: () => string, pause: () => number) {
  const path = $derived(address());

  $effect(() => {
    const asked = path;
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;

    function plan() {
      timer = setTimeout(
        () =>
          void invalidate((url) => url.pathname === asked).finally(() => {
            if (!stopped) plan();
          }),
        untrack(() => (connection.lost ? 2000 : pause())),
      );
    }

    plan();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  });
}
