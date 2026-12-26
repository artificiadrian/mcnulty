<script lang="ts">
  /** A formatted value whose units and signs recede, so the digits carry the reading. */
  let { text }: { text: string } = $props();

  const parts = $derived(text.split(/([\d.,]+)/).filter(Boolean));
</script>

<!--
  One element, so a flex parent keeps the units next to their digits. `opacity` lifts the units above a link that
  covers a table row, so clicks must pass through them.
-->
<span>
  {#each parts as part, index (index)}{#if /^[\d.,]+$/.test(part)}{part}{:else}<span
        class="pointer-events-none opacity-60"
      >
        {part}
      </span>{/if}{/each}
</span>
