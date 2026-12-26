<script lang="ts">
  import { valueParts } from "./format";

  /** A formatted value whose units and signs recede, so the digits carry the reading. A word stands out as it is. */
  let { text }: { text: string } = $props();

  const parts = $derived(valueParts(text));
</script>

<!--
  One element, so a flex parent keeps the units next to their digits. `opacity` lifts the units above a link that
  covers a table row, so clicks must pass through them.
-->
<span>
  {#each parts as { part, unit }, index (index)}{#if !unit}{part}{:else}<span
        class="pointer-events-none opacity-60"
      >
        {part}
      </span>{/if}{/each}
</span>
