<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Addressed } from "./message";

  /** What an opened request or callback shows below its row: its whole address, then its bodies as children. */
  let { sent, children }: { sent: Addressed | null; children: Snippet } = $props();

  /** Bring a request that was opened from the bars into view. */
  function reveal(element: HTMLElement) {
    element.scrollIntoView({ block: "nearest" });
  }
</script>

<div {@attach reveal} class="grid gap-3 border-t border-line bg-raised/50 p-3">
  {#if sent}
    <p class="font-mono wrap-anywhere text-ink">
      {sent.method}
      {sent.host}{sent.url}
    </p>
  {:else}
    <p class="text-dim">Request method and URL unavailable</p>
  {/if}
  {@render children()}
</div>
