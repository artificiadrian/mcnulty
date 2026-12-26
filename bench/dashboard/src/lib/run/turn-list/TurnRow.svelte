<script lang="ts">
  import type { Turn } from "#lib/api/schema.ts";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import { turnSeconds } from "#lib/run/turns.ts";
  import { duration } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import { type flagAt, type Problem, summarize, titleOf } from "./summary";

  /** One turn on one line: what it did, what went wrong and how long it took. */
  let {
    turn,
    problem,
    now,
    current,
    flag,
    inLoop,
    onjump,
  }: {
    turn: Turn;
    problem?: Problem;
    /** Null for a run that has ended. */
    now: number | null;
    /** Whether this turn is at the top of the transcript. */
    current: boolean;
    flag: ReturnType<typeof flagAt>;
    /** Whether the row above already says that these turns repeat. */
    inLoop: boolean;
    onjump: (turn: number) => void;
  } = $props();

  // A live run brings all turns anew each second, and parsing each title again would slow a long list.
  const thought = $derived(turn.thought);
  const title = $derived(titleOf(thought));
  const summary = $derived(summarize(turn, title, now !== null));
</script>

<li>
  <!-- The list finds the row to keep in view by `aria-current`. -->
  <button
    type="button"
    aria-current={current ? "true" : undefined}
    onclick={() => onjump(turn.number)}
    class={[
      "relative flex h-7 w-full items-center gap-2 px-3 text-left -outline-offset-2",
      current
        ? "bg-selected text-ink before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-accent"
        : "hover:bg-hover",
    ]}
  >
    <span class={["w-6 shrink-0 text-right", current ? "text-ink" : "text-dim"]}>{turn.number}</span>
    <span class="flex w-3 shrink-0" title={flag ? "Origin of first flag observation" : undefined}>
      {#if flag === "observed"}<FlagMark />{/if}
    </span>
    <span
      class={[
        "min-w-0 flex-1 truncate",
        summary.kind === "failure" && "text-failed",
        turn.repeats !== null && !current && "text-dim",
        summary.kind === "code" && "font-mono text-dim",
        summary.kind === "state" && (turn.answered ? "font-medium text-ink" : "text-dim"),
      ]}
    >
      {summary.text}
    </span>
    {#if turn.repeats !== null && !inLoop}
      <span class="shrink-0 text-repeat">= {turn.repeats}</span>
    {/if}
    {#if turn.exit !== null}<span class="shrink-0 text-dim">exit {turn.exit}</span>{/if}
    {#if problem?.down}<TargetDown />{/if}
    {#if problem?.errors}<span class="shrink-0 text-trouble">5xx {problem.errors}</span>{/if}
    <span class="w-11 shrink-0 text-right text-dim"><Value text={duration(turnSeconds(turn, now))} /></span>
  </button>
</li>
