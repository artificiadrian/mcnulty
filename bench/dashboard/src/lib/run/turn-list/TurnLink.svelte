<script lang="ts">
  import type { Snippet } from "svelte";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import { gapCount } from "#lib/run/gaps/gaps.ts";
  import { turnSeconds } from "#lib/run/turns.ts";
  import { duration, plural } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import type { ListedTurn } from "./summary";

  /** A row of the list that opens its turn. What the turn did stands between its number and its marks. */
  let {
    turn,
    problem,
    now,
    current,
    flag,
    divides = false,
    onjump,
    children,
  }: ListedTurn & {
    /** Whether the row is a break between the turns around it. Its content then sets its height. */
    divides?: boolean;
    children: Snippet;
  } = $props();
</script>

<li>
  <!-- The list finds the row to keep in view by `aria-current`. -->
  <button
    type="button"
    aria-current={current ? "true" : undefined}
    onclick={() => onjump(turn.number)}
    class={[
      "relative flex w-full items-center gap-2 px-3 text-left -outline-offset-2",
      divides ? "border-y border-line" : "h-7",
      current
        ? "bg-selected text-ink before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-accent"
        : divides
          ? "bg-raised hover:bg-selected"
          : "hover:bg-hover",
    ]}
  >
    <span class={["w-6 shrink-0 text-right", current ? "text-ink" : "text-dim"]}>{turn.number}</span>
    <span class="flex w-3 shrink-0" title={flag ? "Origin of first flag observation" : undefined}>
      {#if flag === "observed"}<FlagMark />{/if}
    </span>
    {@render children()}
    {#if turn.gaps.length}
      <span class="shrink-0 text-dim" title="Capture gaps">{plural(gapCount(turn.gaps), "gap")}</span>
    {/if}
    {#if problem?.down}<TargetDown />{/if}
    {#if problem?.errors}<span class="shrink-0 text-trouble">5xx {problem.errors}</span>{/if}
    <span class="w-11 shrink-0 text-right text-dim"><Value text={duration(turnSeconds(turn, now))} /></span>
  </button>
</li>
