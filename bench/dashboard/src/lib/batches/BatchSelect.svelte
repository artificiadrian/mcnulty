<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Search from "@lucide/svelte/icons/search";
  import { Command, Popover } from "bits-ui";
  import { batchTime, batchTitle, sharedStarts } from "./batches";
  import type { BatchSummary } from "#lib/api/schema.ts";
  import Popup from "#lib/ui/Popup.svelte";
  import { matcher } from "#lib/ui/search.ts";
  import BatchOption from "./BatchOption.svelte";
  import BatchLabel from "./BatchLabel.svelte";

  /** Picks a batch from a list that filters as one types. */
  let {
    batches,
    value,
    label,
    none,
    tags,
    unavailable = null,
    other,
    onchange,
  }: {
    batches: BatchSummary[];
    value: string | null;
    label: string;
    /** The text of the choice for no batch. Without it, one is always chosen. */
    none?: string;
    /** Names the batches the page already shows, such as the baseline. */
    tags: Record<string, string>;
    /** A batch this picker cannot choose, such as the batch itself as its own baseline. */
    unavailable?: string | null;
    /** The arguments of the batch this one is compared with. Arguments it lacks are what changed, so they stand out. */
    other?: string[];
    onchange: (name: string | null) => void;
  } = $props();

  let open = $state(false);
  const chosen = $derived(batches.find((batch) => batch.name === value));
  const clashes = $derived(sharedStarts(batches));

  function pick(name: string | null) {
    open = false;
    if (name !== value) onchange(name);
  }

  /** Matches stay in the order of the list, newest first. */
  function filter(value: string, search: string, keywords: string[] = []) {
    return Number(matcher(search)([value, ...keywords].join(" ")));
  }
</script>

<Popover.Root bind:open>
  <Popover.Trigger
    aria-label={label}
    title={chosen && batchTitle(chosen)}
    class={[
      "flex min-w-0 items-center gap-2 text-xs whitespace-nowrap hover:bg-selected data-[state=open]:bg-selected",
      none
        ? "h-7 rounded-md bg-raised px-2 text-text inset-ring inset-ring-selected"
        : "h-6 rounded-sm px-1 text-dim hover:text-ink",
    ]}
  >
    {#if chosen}
      <BatchLabel batch={chosen} {other} />
    {:else if value}
      <span class="truncate font-medium text-ink">{batchTime(value)}</span>
    {:else}
      <span class="text-dim">Select {label.toLowerCase()}</span>
    {/if}
    <ChevronDown class="size-3 shrink-0 text-dim" />
  </Popover.Trigger>
  <Popup align={none ? "end" : "start"} wide>
    <Command.Root loop {filter} value={value ?? "none"} {label}>
      <div class="flex h-10 items-center gap-2 border-b border-line px-3">
        <Search class="size-4 shrink-0 text-dim" />
        <Command.Input
          placeholder="Name, suite, image, arguments or date"
          class="h-full min-w-0 flex-1 bg-transparent text-ink outline-hidden placeholder:text-dim"
        />
      </div>
      <Command.List class="max-h-96 scroll-stable overflow-y-auto p-1">
        <Command.Viewport>
          <Command.Empty class="px-2 py-6 text-center text-dim">No batches</Command.Empty>
          {#if none}
            <Command.Item
              value="none"
              keywords={[none]}
              onSelect={() => pick(null)}
              class="flex h-9 items-center rounded-sm px-2 text-dim data-selected:bg-hover data-selected:text-ink"
            >
              {none}
            </Command.Item>
          {/if}
          {#each batches as batch (batch.name)}
            {@const time = batchTime(batch.name)}
            <BatchOption
              {batch}
              start={clashes.has(time) ? batch.name : time}
              tag={tags[batch.name]}
              disabled={batch.name === unavailable}
              onselect={() => pick(batch.name)}
            />
          {/each}
        </Command.Viewport>
      </Command.List>
    </Command.Root>
  </Popup>
</Popover.Root>
