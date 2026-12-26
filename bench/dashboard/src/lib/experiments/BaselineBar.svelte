<script lang="ts">
  import type { BatchSummary } from "#lib/api/schema.ts";
  import { batchTime } from "#lib/batches/batches.ts";
  import TextButton from "#lib/ui/TextButton.svelte";

  /** The batch that the others can be compared with. `batch` is missing when the list no longer holds it. */
  let { name, batch, onremove }: { name: string; batch: BatchSummary | undefined; onremove: () => void } =
    $props();
</script>

<div class="flex h-9 items-center gap-3 border-t border-line bg-panel px-6 text-xs text-dim">
  <span class="shrink-0">{batch ? "Baseline" : "Baseline unavailable"}</span>
  {#if batch?.settings?.name}
    <strong class="truncate font-medium text-ink">{batch.settings.name}</strong>
  {/if}
  <span class="shrink-0" title={name}>{batchTime(name)}</span>
  <div class="ml-auto flex shrink-0">
    <TextButton onclick={onremove}>Remove baseline</TextButton>
  </div>
</div>
