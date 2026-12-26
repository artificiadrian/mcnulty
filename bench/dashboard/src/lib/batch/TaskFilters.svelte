<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import { Popover } from "bits-ui";
  import { plural } from "#lib/ui/format.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import { type Filter, filterNames, needsBaseline } from "#lib/navigation/view.ts";
  import Popup from "#lib/ui/Popup.svelte";
  import SearchField from "#lib/ui/SearchField.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import Toggle from "#lib/ui/Toggle.svelte";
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
  // The address follows a moment after each key. Read back too early, it would undo the key and move the caret.
  let typed = $derived(here.view.query);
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
  <Toggle
    pressed={selected === name}
    count={counts[name]}
    roomy
    title={filters[name].hint || undefined}
    onclick={() => {
      open = false;
      void setView({ filter: name });
    }}
  >
    {filters[name].label}
  </Toggle>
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
        <Popup>
          <div class="grid gap-1 border-r border-line p-1">
            {#each more as name (name)}{@render option(name)}{/each}
          </div>
        </Popup>
      </Popover.Root>
    {/if}
  </div>
  <div class="ml-auto flex min-w-0 items-center gap-3 text-xs">
    {#if stale}
      <TextButton tone="accent" title="New results, sort again" onclick={onupdate}>Re-sort</TextButton>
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
    <SearchField
      small
      label="Find a task or error"
      placeholder="Task or error"
      bind:value={
        () => typed,
        (query) => {
          typed = query;
          void setView({ query });
        }
      }
    />
  </div>
</div>
