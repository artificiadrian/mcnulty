<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import { setView } from "#lib/navigation/here.svelte.ts";
  import { plural } from "#lib/ui/format.ts";
  import TextButton from "#lib/ui/TextButton.svelte";

  /** What keeps a comparison from being complete: no baseline, one without data, or runs still to end. */
  let { against, comparison }: { against: string | null; comparison: Comparison | null } = $props();
</script>

{#if !against}
  <p class="border-b border-line bg-panel px-6 py-3 text-sm text-ink">
    Choose a baseline above to compare shared tasks
  </p>
{:else if !comparison}
  <div role="status" class="flex items-center gap-3 border-b border-line bg-panel px-6 py-2 text-xs">
    <strong class="font-medium text-ink">Baseline unavailable</strong>
    <span class="min-w-0 truncate text-dim">{against}</span>
    <span class="shrink-0">Choose another baseline above or</span>
    <TextButton tone="accent" underlined onclick={() => void setView({ against: null, section: "results" })}>
      Remove baseline
    </TextButton>
  </div>
{:else if comparison.unread}
  <p role="status" class="border-b border-line bg-panel px-6 py-1 text-xs text-text">
    <strong class="font-semibold text-ink">Turns and models not compared yet</strong> · Reading {plural(
      comparison.unread,
      "timeline",
    )}
  </p>
{:else if comparison.running}
  <p role="status" class="border-b border-line bg-panel px-6 py-1 text-xs text-text">
    <strong class="font-semibold text-ink">Provisional comparison</strong> · {comparison.running} running
  </p>
{/if}
