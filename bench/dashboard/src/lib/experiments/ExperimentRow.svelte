<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { BatchSummary } from "#lib/api/schema.ts";
  import { batchStates, batchTime, batchTitle } from "#lib/batches/batches.ts";
  import { batchPath } from "#lib/navigation/here.svelte.ts";
  import { charge } from "#lib/outcome/cost.ts";
  import OutcomeBar from "#lib/outcome/OutcomeBar.svelte";
  import { outcomeSegments } from "#lib/outcome/segments.ts";
  import { count, elapsed } from "#lib/ui/format.ts";
  import LiveDot from "#lib/ui/LiveDot.svelte";
  import Value from "#lib/ui/Value.svelte";
  import ExperimentDetails from "./ExperimentDetails.svelte";
  import { experimentLabel, outcomeText, taskCount } from "./experiments";

  /** One batch in the table, with its suite scores below it while `open`. */
  let {
    batch,
    clashes,
    baseline,
    open,
    ontoggle,
    onbaseline,
  }: {
    batch: BatchSummary;
    /** Another batch started in the same minute, so the row shows the full name in place of the time. */
    clashes: boolean;
    /** The batch to compare with, which can be this one. */
    baseline: string | undefined;
    open: boolean;
    ontoggle: () => void;
    onbaseline: (name: string | null) => void;
  } = $props();

  const settings = $derived(batch.settings);
  const selected = $derived(batch.name === baseline);
  const label = $derived(experimentLabel(batch));
  const segments = $derived(outcomeSegments(batch.counts));
  const outcomes = $derived(outcomeText(segments));
</script>

<tbody>
  <tr
    class={[
      "relative h-11 *:border-b *:border-line *:px-2 *:py-0 hover:bg-hover",
      selected ? "bg-selected" : open && "bg-panel",
    ]}
  >
    <th scope="row" class="pl-4! font-normal">
      <div class="flex items-center gap-2">
        <button
          type="button"
          class="relative z-10 grid size-8 shrink-0 place-items-center rounded-sm text-dim hover:bg-selected hover:text-ink"
          aria-expanded={open}
          aria-label="Suite scores for {label}, {batch.name}"
          title={open ? "Hide suite scores" : "Show suite scores"}
          onclick={ontoggle}
        >
          <ChevronRight class={["size-4", open && "rotate-90"]} />
        </button>
        <div class="min-w-0">
          <a
            class="block truncate text-sm font-medium text-ink after:absolute after:inset-0 hover:underline"
            title="{batchTitle(batch)}
{outcomes}"
            href={batchPath(batch.name)}
          >
            {label}
          </a>
          {#if !settings || settings.name || settings.args.length}
            <span class="block truncate font-mono text-dim">
              {#if settings}{settings.name ? settings.image : ""}
                {settings.args.join(" ")}{:else}Unknown settings{/if}
            </span>
          {/if}
        </div>
      </div>
    </th>
    <td class="text-dim">
      {#if !clashes}{batchTime(batch.name)}{:else}
        <span class="block">{batch.name.slice(0, 9)}</span><span class="block">
          {batch.name.slice(9)}
        </span>
      {/if}
    </td>
    <td>
      <span
        class={[
          "flex items-center gap-2",
          batch.state === "running" && "text-accent",
          batch.state === "completed" && "text-dim",
        ]}
      >
        {#if batch.state === "running"}<LiveDot />{/if}
        {batchStates[batch.state]}
      </span>
    </td>
    <td class="text-right">{count(taskCount(batch))}</td>
    <td class="text-right">{count(batch.spending.runs)}</td>
    <td class="pl-5!">
      <span class="sr-only">{outcomes}</span>
      <OutcomeBar {segments} total={batch.spending.runs} thick />
    </td>
    <td class="text-right">
      <div class="grid gap-4 xl:grid-cols-3">
        <span class="font-medium text-ink">{count(batch.counts.pass ?? 0)}</span>
        <span class="max-xl:hidden">{count(batch.counts.fail ?? 0)}</span>
        <span class={["max-xl:hidden", batch.counts.error ? "text-errored" : "text-dim"]}>
          {count(batch.counts.error ?? 0)}
        </span>
      </div>
    </td>
    <td class="text-right whitespace-nowrap">
      <Value text={elapsed(batch.seconds, batch.state === "running")} />
    </td>
    <td class="text-right"><Value text={charge(batch.spending)} /></td>
    <td class="pr-6! text-right">
      {#if baseline && !selected}
        <a
          class="relative z-10 rounded-md bg-raised px-2 py-1 text-ink hover:bg-selected"
          href={batchPath(batch.name, { against: baseline, section: "compare" })}
        >
          Compare
        </a>
      {:else}
        <button
          type="button"
          aria-pressed={selected}
          class="relative z-10 rounded-md px-2 py-1 text-text hover:bg-selected hover:text-ink"
          onclick={() => onbaseline(selected ? null : batch.name)}
        >
          {selected ? "Baseline" : "Set baseline"}
        </button>
      {/if}
    </td>
  </tr>
  {#if open}
    <tr>
      <td colspan="10" class="border-b border-line p-0">
        <ExperimentDetails {batch} {segments} />
      </td>
    </tr>
  {/if}
</tbody>
