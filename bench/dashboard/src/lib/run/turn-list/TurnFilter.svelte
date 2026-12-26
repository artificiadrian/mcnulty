<script lang="ts">
  import type { Show } from "#lib/navigation/view.ts";
  import LiveDot from "#lib/ui/LiveDot.svelte";
  import Toggle from "#lib/ui/Toggle.svelte";

  /** Chooses which turns the list shows and, in a live run, whether the transcript follows the newest. */
  let {
    turns,
    problems,
    show,
    following,
    onfilter,
    onfollow,
  }: {
    /** How many turns the run has. */
    turns: number;
    /** How many of them have a problem. */
    problems: number;
    show: Show;
    /** Null for a run that has ended. */
    following: boolean | null;
    onfilter: (show: Show) => void;
    onfollow: (follow: boolean) => void;
  } = $props();
</script>

<div class="flex h-10 shrink-0 items-center gap-1 border-b border-line px-2 text-xs">
  <Toggle pressed={show === "all"} count={turns} onclick={() => onfilter("all")}>All</Toggle>
  <Toggle pressed={show === "trouble"} count={problems} onclick={() => onfilter("trouble")}>Problems</Toggle>
  {#if following !== null}
    <button
      type="button"
      aria-pressed={following}
      onclick={() => onfollow(!following)}
      class={[
        "ml-auto flex h-6 items-center gap-2 rounded-sm px-2 whitespace-nowrap",
        following ? "text-accent" : "text-dim hover:bg-hover hover:text-ink",
      ]}
    >
      <LiveDot on={following} />
      Follow newest
    </button>
  {/if}
</div>
