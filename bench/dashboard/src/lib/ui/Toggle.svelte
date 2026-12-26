<script lang="ts">
  import type { Snippet } from "svelte";

  /** A choice that is on or off, with how many things it shows. `roomy` for the main filters of a page. */
  let {
    pressed,
    count,
    roomy = false,
    title,
    disabled = false,
    onclick,
    children,
  }: {
    pressed: boolean;
    count?: number;
    roomy?: boolean;
    title?: string;
    disabled?: boolean;
    onclick: () => void;
    children: Snippet;
  } = $props();
</script>

<button
  type="button"
  {title}
  {disabled}
  aria-pressed={pressed}
  {onclick}
  class={[
    "flex shrink-0 items-center justify-between gap-2 px-2 text-xs whitespace-nowrap",
    roomy ? "h-7 rounded-md -outline-offset-2" : "h-6 rounded-sm",
    pressed ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
  ]}
>
  <span>{@render children()}</span>
  {#if count !== undefined}<span class={pressed ? "text-accent" : "text-text"}>{count}</span>{/if}
</button>
