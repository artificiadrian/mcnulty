<script lang="ts">
  import FoldVertical from "@lucide/svelte/icons/fold-vertical";
  import type { Turn } from "#lib/api/schema.ts";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import type { Compacted } from "#lib/run/compactions.ts";
  import { seconds, turnCost, type turnSpans } from "#lib/run/turns.ts";
  import { clock, compact, duration } from "#lib/ui/format.ts";
  import TextButton from "#lib/ui/TextButton.svelte";
  import Value from "#lib/ui/Value.svelte";

  /** Names a turn and sums it up. It sticks to the top while its turn scrolls by. */
  let {
    turn,
    spans,
    start,
    live,
    harnessEnd,
    flag,
    compacted,
    onjump,
  }: {
    turn: Turn;
    spans: ReturnType<typeof turnSpans>;
    /** When the run started. */
    start: number;
    live: boolean;
    harnessEnd: number | null;
    /** Whether this turn produced the first observed flag. */
    flag: boolean;
    /** The input tokens around this turn, if it shortened the context. */
    compacted?: Compacted;
    onjump: (turn: number) => void;
  } = $props();

  const model = $derived(seconds(spans.model));
  const code = $derived(seconds(spans.code));
  /** Before and after, such as "66K → 11K". The second is unknown until the next reply. */
  const context = $derived(
    compacted &&
      [compacted.before, compacted.after]
        .filter((tokens) => tokens !== null)
        .map(compact)
        .join(" → "),
  );
</script>

<!-- It sticks only as far as its parent reaches, so it must stand directly in the turn. -->
<header class="sticky top-0 z-10 flex h-8 items-center gap-3 border-b border-line bg-raised px-4 text-xs">
  <h2 class="font-semibold text-ink">Turn {turn.number}</h2>
  {#if flag}
    <p class="flex items-center gap-2 text-ink"><FlagMark />Flag origin</p>
  {/if}
  {#if turn.compaction}
    <p class="flex items-center gap-2 text-ink">
      <FoldVertical class="size-4 text-dim" />Compacted
      {#if context}<span class="text-dim" title="Context in input tokens">{context}</span>{/if}
    </p>
  {/if}
  {#if turn.repeats !== null}
    {@const first = turn.repeats}
    <TextButton tone="repeat" onclick={() => onjump(first)}>Same output as turn {first}</TextButton>
  {/if}
  <p
    class="ml-auto flex shrink-0 gap-3 text-dim"
    title="At {clock(turn.asked - start)}. Model {duration(model)}, code {duration(code)}. {compact(
      turn.input_tokens,
    )} in, {compact(turn.output_tokens)} out."
  >
    {#if harnessEnd !== null && turn.replied !== null && turn.replied > harnessEnd}
      <span>Reply after exit</span>
    {/if}
    <Value text={turnCost(turn, live)} />
    <Value text={duration(model + code)} />
  </p>
</header>
