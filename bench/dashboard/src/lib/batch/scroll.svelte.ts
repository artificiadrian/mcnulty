import { afterNavigate, beforeNavigate } from "$app/navigation";
import { SvelteMap } from "svelte/reactivity";

/** Where the reader left each batch, so the link back from a run returns to the same row. */
const places = new SvelteMap<string, number>();

/** Call it while the page of a batch starts. */
export function returnToRow() {
  beforeNavigate(({ from, to }) => {
    if (from && to?.params?.attempt) places.set(from.url.pathname + from.url.search, scrollY);
  });

  afterNavigate(({ type, from }) => {
    const place = places.get(location.pathname + location.search);
    if (type !== "link" || !from?.params?.attempt || !place) return;
    // The table can still grow in the first frames after the page appears.
    let tries = 0;
    const restore = () => {
      scrollTo(0, place);
      if (scrollY < place - 1 && ++tries < 10) requestAnimationFrame(restore);
    };
    restore();
  });
}
