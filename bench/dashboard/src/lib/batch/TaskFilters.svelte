<script lang="ts">
  import Search from "@lucide/svelte/icons/search";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import { Popover } from "bits-ui";
  import { plural } from "#lib/ui/format.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import { type Filter, filterNames, needsBaseline } from "#lib/navigation/view.ts";
  import { filters } from "./tasks";

  let {
    counts,
    matched,
    compared,
    stale,
    onupdate,
  }: {
    counts: Record<Filter, number>;
    matched: number | undefined;
    compared: boolean;
    stale: boolean;
    onupdate: () => void;
  } = $props();

  let open = $state(false);
  const selected = $derived(here.view.filter);
  const primary = $derived<Filter[]>(
    compared ? ["all", "worse", "better", "mixed"] : ["all", "failed", "mixed", "error"],
  );
  const more = $derived(
    filterNames.filter(
      (name) =>
        !primary.includes(name) && (compared || !needsBaseline(name)) && (counts[name] || selected === name),
    ),
  );
  const extra = $derived(more.includes(selected));
</script>

{#snippet option(name: Filter)}
  <button
    type="button"
    title={filters[name].hint || undefined}
    aria-pressed={selected === name}
    onclick={() => {
      open = false;
      void setView({ filter: name });
    }}
    class={[
      "flex h-7 shrink-0 items-center justify-between gap-2 rounded-md px-2 text-xs -outline-offset-2",
      selected === name ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
    ]}
  >
    {filters[name].label}
    <span class={selected === name ? "text-accent" : "text-text"}>{counts[name]}</span>
  </button>
{/snippet}

<div class="flex h-12 items-center gap-2 whitespace-nowrap">
  <h2 class="mr-2 font-semibold text-ink">Tasks</h2>
  <div class="flex items-center gap-1" role="group" aria-label="Show tasks">
    {#each primary as name (name)}
      {#if counts[name] || selected === name || name === "all"}{@render option(name)}{/if}
    {/each}
    {#if more.length}
      <Popover.Root bind:open>
        <Popover.Trigger
          class={[
            "flex h-7 items-center gap-2 rounded-md px-2 text-xs hover:bg-hover",
            extra ? "bg-selected text-ink" : "text-dim hover:text-ink",
          ]}
        >
          {extra ? filters[selected].label : "More filters"}{#if extra}<span>{counts[selected]}</span>{/if}
          <ChevronDown class="size-3" />
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Content
            strategy="fixed"
            align="start"
            sideOffset={4}
            class="z-50 max-h-96 w-56 scroll-stable overflow-y-auto rounded-md border border-edge bg-raised shadow-lg"
          >
            <div class="grid gap-1 border-r border-line p-1">
              {#each more as name (name)}{@render option(name)}{/each}
            </div>
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>
    {/if}
  </div>
  <div class="ml-auto flex min-w-0 items-center gap-3 text-xs">
    {#if stale}
      <button
        type="button"
        title="New results, sort again"
        onclick={onupdate}
        class="text-accent hover:underline"
      >
        Re-sort
      </button>
    {/if}
    {#if matched !== undefined}
      <button
        type="button"
        class="text-dim hover:text-ink"
        onclick={() => void setView({ filter: "all", query: "" })}
      >
        {plural(matched, "run")}
        <span class="ml-1 text-text underline decoration-edge underline-offset-2">Clear</span>
      </button>
    {/if}
    <label class="relative min-w-24">
      <Search class="pointer-events-none absolute top-2 left-2 size-3 text-dim" />
      <input
        type="search"
        value={here.view.query}
        oninput={(event) => void setView({ query: event.currentTarget.value })}
        placeholder="Task or error"
        aria-label="Find a task or error"
        class="h-7 w-48 max-w-full rounded-md border border-line bg-raised px-3 pl-7 text-xs text-ink placeholder:text-dim hover:border-edge"
      />
    </label>
  </div>
</div>
