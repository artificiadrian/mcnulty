<script lang="ts">
  import type { BatchSummary } from "#lib/api/schema.ts";
  import { batchTime } from "#lib/batches/batches.ts";
  import ExperimentRow from "./ExperimentRow.svelte";

  /** The batches, one per row. The page sets `--table-top`, where the head sticks. */
  let {
    batches,
    clashes,
    baseline,
    expanded = $bindable(),
    onbaseline,
  }: {
    batches: BatchSummary[];
    /** The start times that do not tell batches apart. Hidden batches count too, so a search changes no row. */
    clashes: Set<string>;
    /** The batch to compare the others with, which a search may have hidden. */
    baseline: string | undefined;
    /** The batch whose suite scores show. */
    expanded: string | null;
    onbaseline: (name: string | null) => void;
  } = $props();
</script>

<table class="w-full table-fixed border-separate border-spacing-0 text-left text-xs" aria-label="Experiments">
  <thead class="sticky top-(--table-top) z-20">
    <tr class="text-dim *:h-8 *:border-b *:border-line *:bg-panel *:px-2 *:font-normal">
      <th scope="col" class="pl-14!">Experiment</th>
      <th scope="col" class="w-28 xl:w-30">Started</th>
      <th scope="col" class="w-24 xl:w-30">Status</th>
      <th scope="col" class="w-14 text-right">Tasks</th>
      <th scope="col" class="w-14 text-right">Runs</th>
      <th scope="col" class="w-32 pl-5! xl:w-44 2xl:w-64">Run outcomes</th>
      <th scope="col" class="w-14 text-right xl:w-48">
        <div class="grid gap-4 xl:grid-cols-3">
          <span>Solved</span>
          <span class="max-xl:hidden">Failed</span>
          <span class="max-xl:hidden">Errored</span>
        </div>
      </th>
      <th
        scope="col"
        class="w-20 text-right xl:w-22"
        title="Total saved run time, excluding work in progress"
      >
        Total time
      </th>
      <th scope="col" class="w-20 text-right xl:w-22" title="Saved charges only, excluding work in progress">
        Cost
      </th>
      <th scope="col" class="w-30 pr-6! text-right">Comparison</th>
    </tr>
  </thead>
  {#each batches as batch (batch.name)}
    {@const open = batch.name === expanded}
    <ExperimentRow
      {batch}
      {baseline}
      {open}
      clashes={clashes.has(batchTime(batch.name))}
      ontoggle={() => (expanded = open ? null : batch.name)}
      {onbaseline}
    />
  {/each}
</table>
