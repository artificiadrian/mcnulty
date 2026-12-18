<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { tick } from "svelte";
  import type { SvelteSet } from "svelte/reactivity";
  import { duration } from "../ui/format";
  import type { RunDetail } from "../api/schema";
  import { findProblems, foldRepeats, serverErrors, summarize, turnSeconds } from "./timeline";
  import type { Show } from "../navigation/view";
  import AnswerMark from "../ui/AnswerMark.svelte";
  import TargetDown from "../ui/TargetDown.svelte";
  import Value from "../ui/Value.svelte";

  /** The outline of the transcript: one row per turn, with the turn at the top of the transcript marked. */
  let {
    run,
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
  const down = $derived(
    new Set(run.incidents.filter((incident) => incident.bad).map((incident) => incident.turn)),
  );
  const tabs = $derived([
    { show: "all", label: "All", turns: run.timeline.length },
    { show: "trouble", label: "Problems", turns: problems.size },
  ] as const);
  const rows = $derived(
    run.timeline
      .filter((turn) => show === "all" || problems.has(turn.number))
      .map((turn) => ({
        turn,
        summary: summarize(turn),
        errors: serverErrors(turn),
        seconds: turnSeconds(turn, live ? now : (turn.replied ?? turn.asked)),
      })),
  );
  const parts = $derived(
    foldRepeats(rows).map((part) => ({
      ...part,
      loop: part.loop && show === "all",
      last: part.rows.at(-1)?.turn.number ?? part.key,
      open: !part.loop || show !== "all" || folds.has(part.key),
    })),
  );

  function toggle(key: number) {
    if (folds.has(key)) folds.delete(key);
    else folds.add(key);
  }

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
    {#snippet row({ turn, summary, errors, seconds }: (typeof rows)[number], inLoop: boolean)}
      {@const marked = turn.number === current}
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
            title={turn.number === run.answer_turn ? "Flag first seen here" : undefined}
          >
            {#if run.has_flag && turn.number === run.answer_turn}<AnswerMark />{/if}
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
          {#if down.has(turn.number)}<TargetDown />{/if}
          {#if errors}<span class="shrink-0 text-trouble">5xx {errors}</span>{/if}
          <span class="w-11 shrink-0 text-right text-dim"><Value text={duration(seconds)} /></span>
        </button>
      </li>
    {/snippet}
    {#each parts as part (part.key)}
      {#if part.loop}
        <li>
          <button
            type="button"
            aria-expanded={part.open}
            aria-current={!part.open && current !== null && part.key <= current && current <= part.last
              ? "true"
              : undefined}
            onclick={() => toggle(part.key)}
            class="flex h-8 w-full items-center gap-2 bg-repeat/12 px-3 text-left -outline-offset-2 hover:bg-repeat/20"
          >
            <ChevronRight class={["ml-2 size-4 shrink-0 text-repeat", part.open && "rotate-90"]} />
            <span class="min-w-0 flex-1 truncate">
              <span class="text-ink">Turns {part.key} to {part.last}</span> repeated output
            </span>
            <span class="shrink-0 text-dim">{part.rows.length} turns</span>
            <span class="min-w-11 shrink-0 text-right whitespace-nowrap text-dim">
              {duration(part.rows.reduce((sum, { seconds }) => sum + seconds, 0))}
            </span>
          </button>
        </li>
      {/if}
      {#if part.open}
        {#each part.rows as item (item.turn.number)}{@render row(item, part.loop)}{/each}
      {/if}
    {:else}
      <li class="px-4 py-6 text-center text-dim">No problems</li>
    {/each}
  </ol>
</div>
