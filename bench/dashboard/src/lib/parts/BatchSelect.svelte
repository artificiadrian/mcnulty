<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Search from "@lucide/svelte/icons/search";
  import { Command, Popover } from "bits-ui";
  import { batchTime, limits, percent } from "../format";
  import type { BatchSummary } from "../schema";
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

  function pick(name: string | null) {
    open = false;
    if (name !== value) onchange(name);
  }

  function args(batch: BatchSummary) {
    return batch.settings ? batch.settings.args.join(" ") || "no arguments" : "unknown settings";
  }
</script>

<Popover.Root bind:open>
  <Popover.Trigger
    aria-label={label}
    title={chosen &&
      [
        chosen.settings?.name,
        args(chosen),
        chosen.settings?.image,
        chosen.settings && limits(chosen.settings),
      ]
        .filter(Boolean)
        .join("\n")}
    class="flex h-8 min-w-0 items-center gap-2 rounded-md bg-raised pr-2 pl-3 whitespace-nowrap inset-ring inset-ring-selected hover:bg-selected data-[state=open]:bg-selected xl:gap-3"
  >
    {#if chosen}
      <BatchLabel batch={chosen} {other} />
    {:else if value}
      <span class="truncate font-medium text-ink">{batchTime(value)}</span>
    {:else}
      <span class="text-dim">Select {label.toLowerCase()}</span>
    {/if}
    <ChevronDown class="size-4 shrink-0 text-dim" />
  </Popover.Trigger>
  <Popover.Portal>
    <Popover.Content
      sideOffset={4}
      align="start"
      class="z-50 w-3xl max-w-[calc(100vw-(--spacing(8)))] overflow-hidden rounded-md border border-edge bg-raised shadow-xl shadow-black/50 outline-hidden"
    >
      <Command.Root loop value={value ?? "none"} {label}>
        <div class="flex h-10 items-center gap-2 border-b border-line px-3">
          <Search class="size-4 shrink-0 text-dim" />
          <Command.Input
            placeholder="Name, arguments or date"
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
              {@const name = batch.settings?.name}
              <Command.Item
                value={batch.name}
                keywords={[batchTime(batch.name), name ?? "", args(batch)]}
                disabled={batch.name === unavailable}
                onSelect={() => pick(batch.name)}
                class="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 rounded-sm p-2  aria-disabled:opacity-40 data-selected:bg-hover"
              >
                <span class="flex min-w-0 items-center gap-2">
                  <span class="truncate font-medium text-ink">{name || batchTime(batch.name)}</span>
                  {#if tags[batch.name]}
                    <span class="shrink-0 rounded-sm bg-selected px-1 text-xs text-ink">
                      {tags[batch.name]}
                    </span>
                  {/if}
                </span>
                <span class="flex gap-3 justify-self-end">
                  {#each batch.scores as { suite, solved } (suite)}
                    <span>
                      {#if batch.scores.length > 1}<span class="text-dim">{suite}</span>{/if}
                      <span class="font-medium text-ink">
                        {solved === null ? "n/a" : `${percent(solved, 1)}%`}
                      </span>
                    </span>
                  {/each}
                </span>
                <span class="flex min-w-0 gap-2 text-xs text-dim">
                  {#if name}<span class="shrink-0">{batchTime(batch.name)}</span>{/if}
                  <span class="truncate font-mono">{args(batch)}</span>
                </span>
                <span class="flex gap-3 justify-self-end text-xs text-dim">
                  {#if batch.live}
                    <span class="text-accent">Running</span>
                  {:else if batch.counts.incomplete || batch.counts.cancelled}
                    <span>Stopped</span>
                  {/if}
                  {#each batch.scores as { suite, scored, tasks } (suite)}<span>{scored}/{tasks}</span>{/each}
                </span>
              </Command.Item>
            {/each}
          </Command.Viewport>
        </Command.List>
      </Command.Root>
    </Popover.Content>
  </Popover.Portal>
</Popover.Root>
