<script lang="ts">
  import type { Snippet } from "svelte";
  import { offset } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import ListRow from "./ListRow.svelte";

  /** One request or callback of a list. `children` is what it shows once opened, and exists only then. */
  let {
    time,
    open,
    alone,
    onclick,
    cells: rest,
    children,
  }: {
    /** Milliseconds since the turn started. */
    time: number;
    open: boolean;
    /** Whether the row is the only one of an opened group. */
    alone?: boolean;
    onclick: () => void;
    /** The columns after the time. */
    cells: Snippet;
    children: Snippet;
  } = $props();
</script>

<ListRow {open} {alone} {onclick} {children}>
  {#snippet cells()}
    <span class="w-12 shrink-0 text-right text-dim"><Value text={offset(time)} /></span>
    {@render rest()}
  {/snippet}
</ListRow>
