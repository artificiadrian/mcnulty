<script lang="ts">
  import type { Snippet } from "svelte";

  /** The heading of a part of a turn, with facts about it as children. */
  let {
    title,
    level = 3,
    over,
    hint,
    children,
  }: {
    title: string;
    level?: 3 | 4;
    /** What follows. A list needs a little more room above it than text. */
    over: "text" | "list";
    /** A tooltip on the title. */
    hint?: string;
    children?: Snippet;
  } = $props();
</script>

<header class={["flex items-center gap-2 text-xs", over === "list" ? "h-7" : "h-6"]}>
  <svelte:element this={`h${level}`} title={hint} class="font-medium text-ink">{title}</svelte:element>
  {@render children?.()}
</header>
