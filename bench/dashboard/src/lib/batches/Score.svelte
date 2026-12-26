<script lang="ts">
  import { percent } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** A suite's score, with its standard error if given. `class` styles the score alone. */
  let {
    solved,
    error = null,
    class: look,
  }: { solved: number | null; error?: number | null; class?: string } = $props();
</script>

{#if solved === null}
  No score
{:else}
  <span class={look}><Value text="{percent(solved, 1)}%" /></span>
  {#if error !== null}<span class="text-dim"> ± {percent(error, 1)}</span>{/if}
{/if}
