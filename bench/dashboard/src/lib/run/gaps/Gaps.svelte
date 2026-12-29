<script lang="ts">
  import type { GapLine } from "#lib/api/schema.ts";
  import Toggle from "#lib/ui/Toggle.svelte";
  import { gapReports, gapText } from "./gaps";

  /** What could not be recorded, one quiet line per kind, with the exact reports on request. */
  let { gaps }: { gaps: GapLine[] } = $props();

  let raw = $state(false);
</script>

<section aria-label="Capture gaps" class="flex items-start gap-3 text-xs/6 text-dim">
  <ul class="min-w-0">
    {#each gaps as gap (gap.kind)}
      <li>
        {gapText(gap)}
        {#if raw}
          {#each gapReports(gap) as report (report)}
            <p class="pl-3 font-mono wrap-anywhere">{report}</p>
          {/each}
        {/if}
      </li>
    {/each}
  </ul>
  <Toggle pressed={raw} onclick={() => (raw = !raw)}>Raw</Toggle>
</section>
