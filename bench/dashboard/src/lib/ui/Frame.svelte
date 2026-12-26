<script lang="ts">
  import type { Snippet } from "svelte";

  /** The bordered box around code, output and lists. Its background shows through a `FoldToggle` directly inside. */
  let { children }: { children?: Snippet } = $props();
</script>

<!-- Clipping without a scroller keeps the sticky "Show less" working inside. -->
<div class="overflow-clip rounded-md border border-line bg-page">{@render children?.()}</div>
