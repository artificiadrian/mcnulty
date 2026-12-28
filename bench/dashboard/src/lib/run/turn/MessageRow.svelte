<script lang="ts">
  import type { Snippet } from "svelte";
  import { offset } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** One request or callback of a list. `children` is what it shows once opened, and exists only then. */
  let {
    time,
    open,
    onclick,
    cells,
    children,
  }: {
    /** Milliseconds since the turn started. */
    time: number;
    open: boolean;
    onclick: () => void;
    /** The columns after the time. */
    cells: Snippet;
    children: Snippet;
  } = $props();
</script>

<li class="border-line not-first:border-t">
  <button
    type="button"
    aria-expanded={open}
    {onclick}
    class={[
      "flex h-7 w-full items-center gap-3 px-3 text-left -outline-offset-2 hover:bg-hover",
      open && "bg-raised",
    ]}
  >
    <span class="w-12 shrink-0 text-right text-dim"><Value text={offset(time)} /></span>
    {@render cells()}
  </button>
  {#if open}{@render children()}{/if}
</li>
