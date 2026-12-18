<script lang="ts">
  import type { Snippet } from "svelte";

  let { title, children }: { title: string; children?: Snippet } = $props();
</script>

<div class="grid min-h-72 place-content-center justify-items-center gap-1 px-4 text-center" role="status">
  <p class="text-sm font-medium text-ink">{title}</p>
  {#if children}<div class="max-w-md text-dim">{@render children()}</div>{/if}
</div>
