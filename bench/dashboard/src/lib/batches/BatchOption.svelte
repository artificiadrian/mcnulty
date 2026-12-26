<script lang="ts">
  import { Command } from "bits-ui";
  import type { BatchSummary } from "#lib/api/schema.ts";
  import Value from "#lib/ui/Value.svelte";
  import { batchArgs, batchStates, batchText, batchTitle, limits } from "./batches";
  import Score from "./Score.svelte";

  /** One batch in the list of a `BatchSelect`. */
  let {
    batch,
    start,
    tag,
    disabled,
    onselect,
  }: {
    batch: BatchSummary;
    /** When it started, or its name if another batch started in the same minute. */
    start: string;
    /** What the page already shows it as, such as the baseline. */
    tag: string | undefined;
    disabled: boolean;
    onselect: () => void;
  } = $props();

  const settings = $derived(batch.settings);
</script>

<Command.Item
  value={batch.name}
  title={batchTitle(batch)}
  keywords={[batchText(batch)]}
  {disabled}
  onSelect={onselect}
  class="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 rounded-sm p-2 aria-disabled:opacity-40 data-selected:bg-hover"
>
  <span class="flex min-w-0 items-center gap-2">
    <span class="truncate font-medium text-ink">{settings?.name || start}</span>
    {#if tag}
      <span class="shrink-0 rounded-sm bg-selected px-1 text-xs text-ink">
        {tag}
      </span>
    {/if}
    {#if batch.state !== "completed"}
      <span class={["shrink-0 text-xs", batch.state === "running" ? "text-accent" : "text-dim"]}>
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
