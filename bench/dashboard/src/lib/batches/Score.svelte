<script lang="ts">
  import { percent } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** A suite's score, with its standard error if given. `headline` lets the score stand out from the error. */
  let {
    solved,
    error = null,
    headline = false,
  }: { solved: number | null; error?: number | null; headline?: boolean } = $props();
</script>

{#if solved === null}
  No score
{:else}
  <span class={headline ? "text-sm font-semibold text-ink" : undefined}>
    <Value text="{percent(solved, 1)}%" />
  </span>
  {#if error !== null}<span class="text-dim"> ± {percent(error, 1)}</span>{/if}
{/if}
