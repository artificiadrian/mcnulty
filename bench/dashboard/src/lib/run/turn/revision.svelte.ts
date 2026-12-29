import { untrack } from "svelte";

/**
 * The turn's revision from when `count` last changed. A live turn gets a new revision with each event, and a part
 * of it whose count stays the same need not load again.
 */
export function asOfCount(source: () => { count: number | string; revision: string }) {
  const count = $derived(source().count);
  const revision = $derived.by(() => {
    void count;
    return untrack(() => source().revision);
  });
  return {
    get revision() {
      return revision;
    },
  };
}
