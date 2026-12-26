<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { HTMLButtonAttributes } from "svelte/elements";
  import { duration } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import { groupSeconds, type TurnGroup } from "./turns";

  /** The row that opens and closes a stretch of repeated output. `now` is null for a run that has ended. */
  let {
    group,
    open,
    now,
    class: look,
    ...rest
  }: { group: TurnGroup; open: boolean; now: number | null } & HTMLButtonAttributes = $props();
</script>

<button
  {...rest}
  type="button"
  aria-expanded={open}
  class={[
    "flex w-full items-center gap-2 bg-repeat/12 text-left text-xs -outline-offset-2 hover:bg-repeat/20",
    look,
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
