<script lang="ts">
  import ArrowDownRight from "@lucide/svelte/icons/arrow-down-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import type { TaskScore } from "#lib/api/schema.ts";
  import { percent } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** The share of solved attempts, with the baseline's share in front when it changed. */
  let { rate, before, change }: TaskScore = $props();
</script>

{#if change}
  <span class="text-dim"><Value text={percent(before ?? 0)} /></span>
  {#if change > 0}<ArrowUpRight class="inline size-3 text-solved" strokeWidth={2.5} />{:else}<ArrowDownRight
      class="inline size-3 text-failed"
      strokeWidth={2.5}
    />{/if}
  <span class="text-ink"><Value text="{percent(rate ?? 0)}%" /></span>
{:else if rate !== null}
  <span class="text-dim"><Value text="{percent(rate)}%" /></span>
{/if}
