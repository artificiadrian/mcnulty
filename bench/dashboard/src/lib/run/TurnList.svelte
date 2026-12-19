<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { tick } from "svelte";
  import type { SvelteSet } from "svelte/reactivity";
  import { duration } from "../ui/format";
  import type { RunDetail, Turn } from "../api/schema";
  import { findProblems, groupSeconds, summarize, toggleFold, type TurnGroup, turnSeconds } from "./timeline";
  import type { Show } from "../navigation/view";
  import AnswerMark from "../ui/AnswerMark.svelte";
  import TargetDown from "../ui/TargetDown.svelte";
  import Value from "../ui/Value.svelte";

  /** The outline of the transcript: one row per turn, with the turn at the top of the transcript marked. */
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

  const live = $derived(run.status === "running");
  const problems = $derived(findProblems(run));
  const tabs = $derived([
    { show: "all", label: "All", turns: run.timeline.length },
    { show: "trouble", label: "Problems", turns: problems.size },
  ] as const);

  let list: HTMLElement;

  // Scrolling the transcript moves the mark, which must stay in view.
  $effect(() => {
    void [current, show];
    void tick().then(() => {
      const row = list.querySelector("[aria-current]")?.getBoundingClientRect();
      const frame = list.getBoundingClientRect();
      if (!row || (row.top >= frame.top && row.bottom <= frame.bottom)) return;
      list.scrollTop += following ? row.bottom - frame.bottom : row.top - frame.top - frame.height / 3;
    });
  });

  const tab = "flex h-6 items-center gap-2 rounded-sm px-2 whitespace-nowrap";
</script>

<div class="flex h-10 shrink-0 items-center gap-1 border-b border-line px-2 text-xs">
  {#each tabs as { show: name, label, turns } (name)}
    <button
      type="button"
      aria-pressed={show === name}
      onclick={() => onfilter(name)}
      class={[tab, show === name ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink"]}
    >
      {label}
      <span class={[show === name ? "text-accent" : "text-text"]}>{turns}</span>
    </button>
  {/each}
  {#if following !== null}
    <button
      type="button"
      aria-pressed={following}
      onclick={() => onfollow(!following)}
      class={[tab, "ml-auto", following ? "text-accent" : "text-dim hover:bg-hover hover:text-ink"]}
    >
      <span class={["size-2 rounded-full", following ? "bg-accent" : "bg-faint"]}></span>
      Follow newest
    </button>
  {/if}
</div>

<div bind:this={list} class="relative min-h-0 flex-1 scroll-stable overflow-y-auto text-xs">
  <ol class="min-h-full border-r border-line">
    {#snippet row(turn: Turn, inLoop: boolean)}
      {@const summary = summarize(turn, live)}
      {@const seconds = turnSeconds(turn, live ? now : null)}
      {@const marked = turn.number === current}
      {@const problem = problems.get(turn.number)}
      <li>
        <button
          type="button"
          aria-current={marked ? "true" : undefined}
          onclick={() => onjump(turn.number)}
          class={[
            "relative flex h-7 w-full items-center gap-2 px-3 text-left -outline-offset-2",
            marked
              ? "bg-selected text-ink before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-accent"
              : "hover:bg-hover",
          ]}
        >
          <span class={["w-6 shrink-0 text-right", marked ? "text-ink" : "text-dim"]}>{turn.number}</span>
          <span
            class="flex w-3 shrink-0"
            title={turn.number === run.observation?.turn ? "Origin of first flag observation" : undefined}
          >
            {#if run.has_flag && turn.number === run.observation?.turn}<AnswerMark />{/if}
          </span>
          <span
            class={[
              "min-w-0 flex-1 truncate",
              summary.kind === "failure" && "text-failed",
              turn.repeats !== null && !marked && "text-dim",
              summary.kind === "code" && "font-mono text-dim",
              summary.kind === "state" && (turn.answered ? "font-medium text-ink" : "text-dim"),
            ]}
          >
            {summary.text}
          </span>
          {#if turn.repeats !== null && !inLoop}
            <span class="shrink-0 text-repeat">= {turn.repeats}</span>
          {/if}
          {#if problem?.down}<TargetDown />{/if}
          {#if problem?.errors}<span class="shrink-0 text-trouble">5xx {problem.errors}</span>{/if}
          <span class="w-11 shrink-0 text-right text-dim"><Value text={duration(seconds)} /></span>
        </button>
      </li>
    {/snippet}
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
            <button
              type="button"
              aria-expanded={open}
              aria-current={!open && current !== null && part.first <= current && current <= part.last
                ? "true"
                : undefined}
              onclick={() => toggleFold(folds, part.first)}
              class="flex h-8 w-full items-center gap-2 bg-repeat/12 px-3 text-left -outline-offset-2 hover:bg-repeat/20"
            >
              <ChevronRight class={["ml-2 size-4 shrink-0 text-repeat", open && "rotate-90"]} />
              <span class="min-w-0 flex-1 truncate">
                <span class="text-ink">Turns {part.first} to {part.last}</span> repeated output
              </span>
              <span class="shrink-0 text-dim">{part.turns.length} turns</span>
              <span class="min-w-11 shrink-0 text-right whitespace-nowrap text-dim">
                <Value text={duration(groupSeconds(part, live ? now : null))} />
              </span>
            </button>
          </li>
        {/if}
        {#if open}
          {#each part.turns as turn (turn.number)}{@render row(turn, part.loop)}{/each}
        {/if}
      {/each}
    {/if}
  </ol>
</div>
