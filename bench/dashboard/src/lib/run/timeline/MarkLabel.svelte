<svelte:options namespace="svg" />

<script lang="ts">
  import type { Snippet } from "svelte";

  /** The text beside a line of the chart. It turns to the line's left side where the right has no room. */
  let {
    x,
    y,
    room,
    gap,
    width,
    children,
  }: {
    /** Where the line is. */
    x: number;
    y: number;
    /** The space the text needs on the right. */
    room: number;
    /** The space between line and text. */
    gap: number;
    /** The width of the chart. */
    width: number;
    children: Snippet;
  } = $props();

  const left = $derived(x > width - room);
</script>

<text x={left ? x - gap : x + gap} {y} text-anchor={left ? "end" : "start"} class="fill-ink text-xs">
  {@render children()}
</text>
