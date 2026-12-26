<script lang="ts">
  import { count } from "./format";

  /** The row under a long text that shows the rest of it or folds it again. */
  let {
    open,
    hidden = 0,
    cut,
    onclick,
  }: {
    open: boolean;
    /** Lines that the fold hides, or 0 when that is unknown. */
    hidden?: number;
    /** How much of the text arrived when its end is missing, such as "100K of 2.5M characters". */
    cut?: string;
    onclick: () => void;
  } = $props();
</script>

<button
  type="button"
  aria-expanded={open}
  {onclick}
  class="sticky bottom-0 flex h-7 w-full items-center gap-2 border-t border-line bg-inherit px-3 text-xs text-dim -outline-offset-2 hover:bg-raised hover:text-ink"
>
  {#if open}
    Show less
  {:else}
    <span class="font-mono text-ink">…</span>
    {hidden > 0 ? `${count(hidden)} more lines` : "More"}
    {#if cut}<span>first {cut} kept</span>{/if}
  {/if}
</button>
