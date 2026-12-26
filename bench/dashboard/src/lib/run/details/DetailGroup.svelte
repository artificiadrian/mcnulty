<script lang="ts">
  import type { Snippet } from "svelte";

  /** One subject among the details of a run, under its heading. */
  let { title, children }: { title: string; children: Snippet } = $props();
</script>

<div>
  <h2 class="mb-2 border-b border-line pb-2 text-sm font-medium text-ink">{title}</h2>
  {@render children()}
</div>
