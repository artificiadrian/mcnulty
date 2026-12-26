<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { duration } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import { groupSeconds, type TurnGroup } from "./turns";

  /** The row that opens and closes a stretch of repeated output. `now` is null for a run that has ended. */
  let {
    group,
    open,
    now,
    inside,
    current = false,
    marker,
    onclick,
  }: {
    group: TurnGroup;
    open: boolean;
    now: number | null;
    inside: "transcript" | "list";
    /** Whether the turn at the top of the transcript is folded in here. */
    current?: boolean;
    /** The turn this row stands for when the transcript looks for the one at its top. */
    marker?: number;
    onclick: () => void;
  } = $props();

  const looks = { transcript: "mb-2 h-9 border-y border-line px-4", list: "h-8 pr-3 pl-5" };
</script>

<button
  type="button"
  aria-expanded={open}
  aria-current={current ? "true" : undefined}
  data-turn={marker}
  {onclick}
  class={[
    "flex w-full items-center gap-2 bg-repeat/12 text-left text-xs -outline-offset-2 hover:bg-repeat/20",
    looks[inside],
  ]}
>
  <ChevronRight class={["size-4 shrink-0 text-repeat", open && "rotate-90"]} />
  <span class="min-w-0 flex-1 truncate">
    <span class="text-ink">Turns {group.first} to {group.last}</span> repeated output
  </span>
  <span class="shrink-0 text-dim">{group.turns.length} turns</span>
  <span class="min-w-11 shrink-0 text-right whitespace-nowrap text-dim">
    <Value text={duration(groupSeconds(group, now))} />
  </span>
</button>
