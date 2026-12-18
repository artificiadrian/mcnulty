import { invalidate } from "$app/navigation";
import { untrack } from "svelte";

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
          void invalidate(asked).finally(() => {
            if (!stopped) plan();
          }),
        untrack(pause),
      );
    }

    plan();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  });
}
