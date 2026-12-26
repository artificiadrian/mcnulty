<script lang="ts">
  import { type ListedTurn, summarize, titleOf } from "./summary";
  import TurnLink from "./TurnLink.svelte";

  /** One turn on one line: what it did, what went wrong and how long it took. */
  let {
    turn,
    now,
    current,
    inLoop,
    ...listed
  }: ListedTurn & {
    /** Whether the row above already says that these turns repeat. */
    inLoop: boolean;
  } = $props();

  // A live run brings all turns anew each second, and parsing each title again would slow a long list.
  const thought = $derived(turn.thought);
  const title = $derived(titleOf(thought));
  const summary = $derived(summarize(turn, title, now !== null));
</script>

<TurnLink {turn} {now} {current} {...listed}>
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
</TurnLink>
