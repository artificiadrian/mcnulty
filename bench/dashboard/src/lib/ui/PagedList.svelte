<script lang="ts">
  import type { ComponentProps, Snippet } from "svelte";
  import Pager from "./Pager.svelte";
  import TextButton from "./TextButton.svelte";

  /**
   * Rows that load in parts, with the steps between the parts below them. While another part loads, the earlier
   * rows stay and recede.
   */
  let {
    failed,
    onretry,
    children,
    ...pager
  }: ComponentProps<typeof Pager> & {
    /** Whether the part could not load. */
    failed: boolean;
    onretry: () => void;
    /** The rows, each an `li`. */
    children: Snippet;
  } = $props();
</script>

<!-- The turn's header sticks above the rows. -->
<div class="scroll-mt-8 text-xs">
  {#if pager.shown}
    <ol aria-busy={pager.loading} class={[pager.loading && "opacity-50"]}>{@render children()}</ol>
  {:else if pager.loading}
    <p class="px-3 py-1 text-xs/5 text-dim">Loading</p>
  {/if}
  {#if failed}
    <p class={["px-3 py-1 text-xs/5 text-dim", pager.shown && "border-t border-line"]}>
      List unavailable
      <span class="ml-2"><TextButton underlined onclick={onretry}>Retry</TextButton></span>
    </p>
  {/if}
  <Pager {...pager} />
</div>
