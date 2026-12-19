<script lang="ts">
  import type { Snippet } from "svelte";

  /** A box beside a point of the window. It turns to the side that has room. */
  let { id, x, y, children }: { id?: string; x: number; y: number; children: Snippet } = $props();

  let width = $state(0);
  let height = $state(0);
  let windowWidth = $state(0);
  let windowHeight = $state(0);

  const left = $derived(Math.max(8, Math.min(x + 12, windowWidth - width - 8)));
  const top = $derived(y + 16 + height > windowHeight - 8 ? y - height - 12 : y + 16);
</script>

<svelte:window bind:innerWidth={windowWidth} bind:innerHeight={windowHeight} />

<div
  bind:offsetWidth={width}
  bind:offsetHeight={height}
  {id}
  role="tooltip"
  style:--x="{left}px"
  style:--y="{Math.max(8, top)}px"
  class="pointer-events-none fixed top-(--y) left-(--x) z-50 w-max max-w-80 rounded-md border border-edge bg-raised px-3 py-2 text-xs shadow-lg shadow-black/40"
>
  {@render children()}
</div>
