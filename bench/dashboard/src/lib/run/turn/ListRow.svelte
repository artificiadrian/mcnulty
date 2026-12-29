<script lang="ts">
  import type { Snippet } from "svelte";

  /** One row of a list in a turn. `children` is what it shows once opened, and exists only then. */
  let {
    open,
    alone = false,
    onclick,
    cells,
    children,
  }: {
    open: boolean;
    /** Whether the row is the only one of an opened group, whose own row already says the same. */
    alone?: boolean;
    onclick: () => void;
    cells: Snippet;
    children: Snippet;
  } = $props();
</script>

<li class="border-line not-first:border-t">
  {#if !alone}
    <button
      type="button"
      aria-expanded={open}
      {onclick}
      class={[
        "flex h-7 w-full items-center gap-3 px-3 text-left -outline-offset-2 hover:bg-hover",
        open && "bg-raised",
      ]}
    >
      {@render cells()}
    </button>
  {/if}
  {#if open || alone}
    <div class={[!alone && "border-t border-line"]}>{@render children()}</div>
  {/if}
</li>
