<script lang="ts">
  import { count } from "./format";

  /** Steps through a list that shows only a part of its rows. Nothing shows when one part holds all of them. */
  let {
    first,
    shown,
    total,
    size,
    loading,
    onpage,
  }: {
    /** How many rows come before those that show. */
    first: number;
    shown: number;
    total: number;
    /** How many rows a part has. */
    size: number;
    loading: boolean;
    /** Gets the position of the row to start at. */
    onpage: (first: number) => void;
  } = $props();

  let bar = $state<HTMLElement>();

  function turn(start: number) {
    onpage(start);
    // The reader is at the end of the rows and goes on at the start of the next ones.
    bar?.parentElement?.scrollIntoView({ block: "start" });
  }
</script>

{#snippet step(label: string, start: number, possible: boolean)}
  <button
    type="button"
    disabled={loading || !possible}
    onclick={() => turn(start)}
    class="h-6 rounded-sm px-2 text-text enabled:hover:bg-hover enabled:hover:text-ink disabled:text-faint"
  >
    {label}
  </button>
{/snippet}

{#if first > 0 || total > size}
  <nav
    bind:this={bar}
    aria-label="Parts of the list"
    class="flex h-8 items-center gap-1 border-t border-line px-3 text-xs"
  >
    <span class="mr-auto text-dim">
      {#if loading}Loading{:else}{shown ? `${count(first + 1)} to ${count(first + shown)}` : "None"} of {count(
          total,
        )}{/if}
    </span>
    {@render step("Previous", Math.max(0, first - size), first > 0)}
    {@render step("Next", first + size, first + shown < total)}
  </nav>
{/if}
