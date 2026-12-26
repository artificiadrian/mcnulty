<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import { type Sort, sorts } from "#lib/navigation/view.ts";

  /** Sorts the tasks by a column, and turns the order when they already are. `marks` lines up with the attempts below. */
  let { sort, label, align }: { sort: Sort; label: string; align: "left" | "right" | "marks" } = $props();

  const active = $derived(here.view.sort === sort);
  const places = { left: "px-2", right: "flex-row-reverse px-2", marks: "px-1" };

  function choose() {
    const { sort: current, direction } = here.view;
    const turned = direction === "up" ? "down" : "up";
    void setView({ sort, direction: sort === current ? turned : sorts[sort] });
  }
</script>

<button
  type="button"
  onclick={choose}
  class={[
    "flex h-7 w-full items-center gap-1 whitespace-nowrap -outline-offset-2 hover:text-ink",
    active ? "text-ink" : "text-dim",
    places[align],
  ]}
>
  {label}
  <ChevronDown
    class={["size-3 shrink-0", !active && "hidden", here.view.direction === "up" && "rotate-180"]}
    strokeWidth={2.5}
  />
</button>
