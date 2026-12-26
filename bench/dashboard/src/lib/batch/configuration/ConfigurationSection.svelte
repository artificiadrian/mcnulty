<script lang="ts">
  import type { Snippet } from "svelte";

  /** A group of settings as pairs of `dt` and `dd`. Without any it says that they are unknown. */
  let { title, children }: { title: string; children?: Snippet } = $props();
</script>

<h2 class="border-t border-line pt-4 text-sm font-semibold text-ink first:border-t-0 first:pt-0">{title}</h2>
{#if children}
  <dl class="grid grid-cols-[--spacing(40)_minmax(0,1fr)] gap-x-4 gap-y-3">{@render children()}</dl>
{:else}
  <p class="text-dim">Unknown</p>
{/if}
