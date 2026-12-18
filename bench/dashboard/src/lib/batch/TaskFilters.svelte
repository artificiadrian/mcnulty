<script lang="ts">
  import Search from "@lucide/svelte/icons/search";
  import { here, setView } from "../navigation/here.svelte";
  import { type Filter, filterNames, filters } from "./tasks";

  let {
    counts,
    compared,
    stale,
    onupdate,
  }: { counts: Record<Filter, number>; compared: boolean; stale: boolean; onupdate: () => void } = $props();

  // Most batches need only a few of the filters, so an empty one shows only while it is chosen.
  const listed = $derived(
    filterNames.filter(
      (name) =>
        (compared || (name !== "better" && name !== "worse")) &&
        (counts[name] || name === "all" || name === here.view.filter),
    ),
  );
</script>

<div class="flex items-start gap-3 py-2">
  <div class="flex min-w-0 flex-wrap gap-1" role="group" aria-label="Show tasks">
    {#each listed as name (name)}
      {@const active = here.view.filter === name}
      <button
        type="button"
        title={filters[name].hint || undefined}
        aria-pressed={active}
        onclick={() => void setView({ filter: name })}
        class={[
          "flex h-7 shrink-0 items-center gap-2 rounded-md px-2 text-xs whitespace-nowrap -outline-offset-2",
          active ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
        ]}
      >
        {filters[name].label}
        <span class={[active ? "text-accent" : counts[name] ? "text-text" : "text-faint"]}>
          {counts[name]}
        </span>
      </button>
    {/each}
  </div>
  <div class="ml-auto flex shrink-0 items-center gap-2">
    <button
      type="button"
      onclick={onupdate}
      class={[
        "h-7 rounded-md px-2 text-xs whitespace-nowrap text-accent hover:bg-hover",
        !stale && "invisible",
      ]}
    >
      New results, sort again
    </button>
    <label class="relative">
      <Search class="pointer-events-none absolute top-2 left-2 size-3 text-dim" />
      <input
        type="search"
        value={here.view.query}
        oninput={(event) => void setView({ query: event.currentTarget.value })}
        placeholder="Find a task"
        aria-label="Find a task"
        class="h-7 w-40 rounded-md border border-line bg-raised px-3 pl-7 text-xs text-ink placeholder:text-dim hover:border-edge"
      />
    </label>
  </div>
</div>
