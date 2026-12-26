<script lang="ts">
  import type { Snippet } from "svelte";

  /** Fills the rest of a column and scrolls, with a line between the content and the space for the scrollbar. */
  let {
    label,
    box = $bindable(),
    content = $bindable(),
    children,
  }: {
    /** Names the scroller as a section of the page. */
    label?: string;
    /** The element that scrolls. */
    box?: HTMLElement;
    /** The element inside, which grows with its content. */
    content?: HTMLElement;
    children: Snippet;
  } = $props();
</script>

<svelte:element
  this={label ? "section" : "div"}
  bind:this={box}
  aria-label={label}
  class="relative min-h-0 flex-1 scroll-stable overflow-y-auto"
>
  <div bind:this={content} class="min-h-full border-r border-line">{@render children()}</div>
</svelte:element>
