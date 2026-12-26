<script lang="ts">
  import { tick } from "svelte";
  import type { SvelteSet } from "svelte/reactivity";
  import type { RunDetail, Turn } from "#lib/api/schema.ts";
  import { findProblems, flagAt, type ListedTurn } from "./summary";
  import { compactions } from "#lib/run/compactions.ts";
  import { toggleFold, type TurnGroup } from "#lib/run/turns.ts";
  import type { Show } from "#lib/navigation/view.ts";
  import RepeatedTurns from "#lib/run/RepeatedTurns.svelte";
  import Scroller from "#lib/ui/Scroller.svelte";
  import CompactionRow from "./CompactionRow.svelte";
  import TurnFilter from "./TurnFilter.svelte";
  import TurnRow from "./TurnRow.svelte";

  /** The outline of the transcript: one row per turn, with the turn that the reader is at marked. */
  let {
    run,
    groups,
    now,
    current,
    show,
    following,
    folds,
    onjump,
    onfilter,
    onfollow,
  }: {
    run: RunDetail;
    groups: TurnGroup[];
    now: number;
    current: number | null;
    show: Show;
    /** Whether the transcript keeps the newest turn in view. Null for a run that has ended. */
    following: boolean | null;
    folds: SvelteSet<number>;
    onjump: (turn: number) => void;
    onfilter: (show: Show) => void;
    onfollow: (follow: boolean) => void;
  } = $props();

  /** Null for a run that has ended. */
  const until = $derived(run.status === "running" ? now : null);
  const problems = $derived(findProblems(run));
  const compacted = $derived(new Map(compactions(run.timeline).map((facts) => [facts.turn, facts])));

  // The page passes `show` anew with every answer of a live run. Only a changed value may move the list.
  const filter = $derived(show);

  let list = $state<HTMLElement>();

  // Scrolling the transcript moves the mark, which must stay in view.
  $effect(() => {
    void [current, filter];
    void tick().then(() => {
      // Read after the tick, `following` does not run this again when it changes.
      const row = list?.querySelector("[aria-current]")?.getBoundingClientRect();
      const frame = list?.getBoundingClientRect();
      if (!list || !frame || !row || (row.top >= frame.top && row.bottom <= frame.bottom)) return;
      list.scrollTop += following ? row.bottom - frame.bottom : row.top - frame.top - frame.height / 3;
    });
  });
</script>

{#snippet row(turn: Turn, inLoop: boolean)}
  {@const listed: ListedTurn = {
    turn,
    problem: problems.get(turn.number),
    now: until,
    current: turn.number === current,
    flag: flagAt(run, turn.number),
    onjump,
  }}
  {@const compaction = compacted.get(turn.number)}
  {#if compaction}
    <CompactionRow {...listed} {compaction} />
  {:else}
    <TurnRow {...listed} {inLoop} />
  {/if}
{/snippet}

<TurnFilter turns={run.timeline.length} problems={problems.size} {show} {following} {onfilter} {onfollow} />

<Scroller bind:box={list}>
  <ol class="text-xs">
    {#if show === "trouble"}
      {#each run.timeline.filter((turn) => problems.has(turn.number)) as turn (turn.number)}
        {@render row(turn, false)}
      {:else}
        <li class="px-4 py-6 text-center text-dim">No problems</li>
      {/each}
    {:else}
      {#each groups as part (part.first)}
        {@const open = !part.loop || folds.has(part.first)}
        {#if part.loop}
          <li>
            <RepeatedTurns
              inside="list"
              group={part}
              {open}
              now={until}
              current={!open && current !== null && part.first <= current && current <= part.last}
              onclick={() => toggleFold(folds, part.first)}
            />
          </li>
        {/if}
        {#if open}
          {#each part.turns as turn (turn.number)}{@render row(turn, part.loop)}{/each}
        {/if}
      {/each}
    {/if}
  </ol>
</Scroller>
