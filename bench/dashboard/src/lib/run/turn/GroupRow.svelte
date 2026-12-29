<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Sizes } from "#lib/api/schema.ts";
  import { count, offset } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import { sizeRange } from "./group";
  import ListRow from "./ListRow.svelte";

  /** Similar requests or callbacks on one row, such as `2,999 × POST /login`. */
  let {
    times,
    rare = false,
    sizes,
    sizeOf,
    first,
    open,
    onclick,
    what,
    facts,
    children,
  }: {
    /** How many the row stands for. */
    times: number;
    /** Whether it is the odd one beside a far larger group. */
    rare?: boolean;
    sizes: Sizes;
    /** Which bodies the sizes are of. */
    sizeOf: "Request body" | "Response body";
    /** When the first one was sent, in milliseconds since the turn started. */
    first: number;
    open: boolean;
    onclick: () => void;
    /** What they have in common. */
    what: Snippet;
    /** More columns, between the size and the time. */
    facts?: Snippet;
    children: Snippet;
  } = $props();
</script>

<ListRow {open} {onclick} {children}>
  {#snippet cells()}
    <span class={["w-14 shrink-0 text-right xl:w-20", rare ? "font-semibold text-ink" : "text-text"]}>
      {count(times)}<span class="font-normal text-dim">&nbsp;×</span>
    </span>
    <span class="flex min-w-0 flex-1 items-center gap-3">{@render what()}</span>
    <span class="w-24 shrink-0 text-right whitespace-nowrap text-dim xl:w-28" title={sizeOf}>
      {sizeRange(sizes)}
    </span>
    {@render facts?.()}
    <span class="w-12 shrink-0 text-right text-dim" title="First sent"><Value text={offset(first)} /></span>
  {/snippet}
</ListRow>
