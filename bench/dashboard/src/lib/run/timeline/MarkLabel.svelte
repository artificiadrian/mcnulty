<svelte:options namespace="svg" />

<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Side } from "./marks";

  /** The text beside a line of the chart. */
  let {
    x,
    y,
    gap,
    side,
    children,
  }: {
    /** Where the line is. */
    x: number;
    y: number;
    /** The space between line and text. */
    gap: number;
    /** The side of the line that the text stands on. */
    side: Side;
    children: Snippet;
  } = $props();
</script>

<text
  x={side === "left" ? x - gap : x + gap}
  {y}
  text-anchor={side === "left" ? "end" : "start"}
  class="fill-ink text-xs"
>
  {@render children()}
</text>
