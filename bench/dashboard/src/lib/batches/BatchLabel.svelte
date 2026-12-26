<script lang="ts">
  import { argPairs, batchTime } from "./batches";
  import type { BatchSummary } from "#lib/api/schema.ts";

  let { batch, other }: { batch: BatchSummary; other?: string[] } = $props();

  const settings = $derived(batch.settings);
  const theirs = $derived(other && argPairs(other));
</script>

{#if settings?.name || settings?.args.length}
  {#if settings.name}
    <span class="truncate font-medium text-text">{settings.name}</span>
  {:else}
    <span class="truncate font-mono text-xs">
      {#each argPairs(settings.args) as pair, index (index)}
        <span class={["not-last:mr-2", theirs?.includes(pair) ? "text-dim" : "text-ink"]}>{pair}</span>
      {/each}
    </span>
  {/if}
  <span class="shrink-0 text-xs text-dim">{batchTime(batch.name)}</span>
{:else}
  <span class="font-medium text-text">{batchTime(batch.name)}</span>
{/if}
