<script lang="ts">
  import type { Snippet } from "svelte";

  /** What an opened group shows below its row: a list of its own, set in so that it reads as a part of the row. */
  let { children }: { children: Snippet } = $props();
</script>

<div class="bg-raised/50 pl-6">
  <div class="border-l border-line">{@render children()}</div>
</div>
