<script lang="ts">
  import type { Snippet } from "svelte";

  let { label, title, children }: { label: string; title?: string; children: Snippet } = $props();
</script>

<div {title} class="flex flex-col-reverse">
  <dt class="text-xs/4 whitespace-nowrap text-dim">{label}</dt>
  <dd class="flex items-center gap-2 font-medium whitespace-nowrap text-ink">
    {@render children()}
  </dd>
</div>
