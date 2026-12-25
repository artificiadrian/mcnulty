<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Search from "@lucide/svelte/icons/search";
  import { Command, Popover } from "bits-ui";
  import { batchTime, limits } from "../ui/format";
  import type { BatchSummary } from "../api/schema";
  import { batchStates } from "../ui/status";
  import Value from "../ui/Value.svelte";
  import { matcher } from "../ui/search";
  import Score from "../batch/Score.svelte";
  import { batchArgs, batchText, batchTitle, sharedStarts } from "./batches";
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
  <Popover.Portal>
    <!-- With the default placement, choosing an item by key or opening the list scrolls the page. -->
    <Popover.Content
      strategy="fixed"
      sideOffset={4}
      align={none ? "end" : "start"}
      class="z-50 w-3xl max-w-[calc(100vw-(--spacing(8)))] overflow-hidden rounded-md border border-edge bg-raised shadow-xl shadow-black/50 outline-hidden"
    >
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
              {@const settings = batch.settings}
              {@const time = batchTime(batch.name)}
              {@const start = clashes.has(time) ? batch.name : time}
              <Command.Item
                value={batch.name}
                title={batchTitle(batch)}
                keywords={[batchText(batch)]}
                disabled={batch.name === unavailable}
                onSelect={() => pick(batch.name)}
                class="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 rounded-sm p-2 aria-disabled:opacity-40 data-selected:bg-hover"
              >
                <span class="flex min-w-0 items-center gap-2">
                  <span class="truncate font-medium text-ink">{settings?.name || start}</span>
                  {#if tags[batch.name]}
                    <span class="shrink-0 rounded-sm bg-selected px-1 text-xs text-ink">
                      {tags[batch.name]}
                    </span>
                  {/if}
                  {#if batch.state !== "completed"}
                    <span
                      class={["shrink-0 text-xs", batch.state === "running" ? "text-accent" : "text-dim"]}
                    >
                      {batchStates[batch.state]}
                    </span>
                  {/if}
                  {#if settings}
                    <span class="truncate font-mono text-xs text-dim">{settings.image}</span>
                  {/if}
                </span>
                <span class="row-span-2 flex gap-3 text-right">
                  {#each batch.scores as { suite, solved, scored, tasks } (suite)}
                    <span class="grid text-xs text-dim" title="{suite} · {scored}/{tasks} tasks scored">
                      <span class="max-w-24 truncate text-text">{suite}</span>
                      <span class="flex items-baseline justify-end gap-1">
                        <span class="text-sm font-medium text-ink">
                          <Score {solved} />
                        </span>
                        {scored}/{tasks}
                      </span>
                    </span>
                  {/each}
                </span>
                <span class="flex min-w-0 gap-3 text-xs text-dim">
                  {#if settings?.name}<span class="shrink-0">{start}</span>{/if}
                  {#if settings}
                    <span class="shrink-0">{settings.repeat}× <Value text={limits(settings)} /></span>
                  {/if}
                  <span class="truncate font-mono">{batchArgs(batch)}</span>
                </span>
              </Command.Item>
            {/each}
          </Command.Viewport>
        </Command.List>
      </Command.Root>
    </Popover.Content>
  </Popover.Portal>
</Popover.Root>
