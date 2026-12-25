<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import LoadingLine from "#lib/navigation/LoadingLine.svelte";
  import Wordmark from "#lib/navigation/Wordmark.svelte";
  import OutcomeBar from "#lib/batch/OutcomeBar.svelte";
  import ExperimentDetails from "#lib/batch/ExperimentDetails.svelte";
  import { outcomeSegments } from "#lib/batch/tasks.ts";
  import { batchStates, statuses } from "#lib/ui/status.ts";
  import Search from "@lucide/svelte/icons/search";
  import { snapshot } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { batchTime, charge, count, duration } from "#lib/ui/format.ts";
  import Notice from "#lib/ui/Notice.svelte";
  import Value from "#lib/ui/Value.svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  let toolbarHeight = $state(0);
  let query = $state("");
  let against = $state<string | null>(null);
  let expanded = $state<string | null>(null);
  snapshot({
    capture: () => ({ query, against, expanded }),
    restore: (state) => ({ query, against, expanded } = state),
  });

  const batches = $derived(data.batches);
  const newest = $derived(batches[0]);
  const baseline = $derived(batches.find((batch) => batch.name === against));
  const starts = $derived(Map.groupBy(batches, (batch) => batchTime(batch.name)));
  const visible = $derived.by(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return batches;
    return batches.filter(({ name, settings, scores }) => {
      const fields = [
        name,
        batchTime(name),
        settings?.name,
        settings?.image,
        ...(settings?.args ?? []),
        ...scores.map((score) => score.suite),
      ];
      const text = fields.join(" ").toLowerCase();
      return words.every((word) => text.includes(word));
    });
  });
</script>

<svelte:head><title>Experiments, McNulty Bench</title></svelte:head>

<main class="pb-12">
  {#if newest}
    <div bind:offsetHeight={toolbarHeight} class="sticky top-(--header) z-20 border-b border-line bg-page">
      <div class="flex h-14 items-center gap-3 px-6">
        <h1 class="text-lg font-semibold text-ink">Experiments</h1>
        <span class="text-lg font-semibold text-dim" aria-live="polite">
          {query ? `${count(visible.length)} of ${count(batches.length)}` : count(batches.length)}
        </span>
        <label class="relative ml-auto">
          <Search class="pointer-events-none absolute top-2 left-2 size-4 text-dim" />
          <input
            type="search"
            aria-label="Find experiments"
            placeholder="Name, suite, image, arguments or date"
            bind:value={query}
            class="h-8 w-72 rounded-md border border-line bg-raised pr-3 pl-8 text-xs text-ink placeholder:text-dim hover:border-edge"
          />
        </label>
        <a
          href={resolve("/[batch]", { batch: newest.name })}
          class="rounded-md bg-raised px-3 text-xs/8 font-medium text-ink inset-ring inset-ring-selected hover:bg-selected"
        >
          Open latest
        </a>
        <div class="ml-2 border-l border-line pl-5"><Wordmark /></div>
      </div>
      {#if against}
        <div class="flex h-9 items-center gap-3 border-t border-line bg-panel px-6 text-xs text-dim">
          <span class="shrink-0">{baseline ? "Baseline" : "Baseline unavailable"}</span>
          {#if baseline?.settings?.name}
            <strong class="truncate font-medium text-ink">{baseline.settings.name}</strong>
          {/if}
          <span class="shrink-0" title={against}>{batchTime(against)}</span>
          <button
            type="button"
            class="ml-auto shrink-0 text-text hover:underline"
            onclick={() => (against = null)}
          >
            Remove baseline
          </button>
        </div>
      {/if}
      <LoadingLine />
    </div>

    {#if visible.length}
      <table
        style:--table-top="calc(var(--header) + {toolbarHeight}px)"
        class="w-full table-fixed border-separate border-spacing-0 text-left text-xs"
        aria-label="Experiments"
      >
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
            <th
              scope="col"
              class="w-20 text-right xl:w-22"
              title="Saved charges only, excluding work in progress"
            >
              Cost
            </th>
            <th scope="col" class="w-30 pr-6! text-right">Comparison</th>
          </tr>
        </thead>
        {#each visible as batch (batch.name)}
          {@const settings = batch.settings}
          {@const time = batchTime(batch.name)}
          {@const selected = batch.name === against}
          {@const open = batch.name === expanded}
          {@const label = settings?.name || settings?.image || batch.name}
          {@const segments = outcomeSegments(batch.counts)}
          {@const outcomes = segments
            .map(({ status, size }) => count(size) + " " + statuses[status].word)
            .join(" · ")}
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
                    onclick={() => (expanded = open ? null : batch.name)}
                  >
                    <ChevronRight class={["size-4", open && "rotate-90"]} />
                  </button>
                  <div class="min-w-0">
                    <a
                      class="block truncate text-sm font-medium text-ink after:absolute after:inset-0 hover:underline"
                      title={[
                        batch.name,
                        settings?.name,
                        settings?.image,
                        settings?.args.join(" "),
                        batch.scores.map((score) => score.suite).join(", "),
                        outcomes,
                      ]
                        .filter(Boolean)
                        .join("\n")}
                      href={resolve("/[batch]", { batch: batch.name })}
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
                {#if starts.get(time)?.length === 1}{time}{:else}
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
                  {#if batch.state === "running"}<span class="size-2 rounded-full bg-accent"></span>{/if}
                  {batchStates[batch.state]}
                </span>
              </td>
              <td class="text-right">{count(batch.scores.reduce((sum, score) => sum + score.tasks, 0))}</td>
              <td class="text-right">{count(batch.spending.runs)}</td>
              <td class="pl-5!">
                <span class="sr-only">{outcomes}</span>
                <OutcomeBar {segments} total={batch.spending.runs} class="h-2" />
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
              <td class="text-right whitespace-nowrap"><Value text={duration(batch.seconds)} /></td>
              <td class="text-right"><Value text={charge(batch.spending)} /></td>
              <td class="pr-6! text-right">
                {#if baseline && !selected}
                  <a
                    class="relative z-10 rounded-md bg-raised px-2 py-1 text-ink hover:bg-selected"
                    href={resolve(`/[batch]?against=${encodeURIComponent(baseline.name)}`, {
                      batch: batch.name,
                    })}
                  >
                    Compare
                  </a>
                {:else}
                  <button
                    type="button"
                    aria-pressed={selected}
                    class="relative z-10 rounded-md px-2 py-1 text-text hover:bg-selected hover:text-ink"
                    onclick={() => (against = selected ? null : batch.name)}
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
        {/each}
      </table>
    {:else}
      <Notice title="No matching experiments">
        <button type="button" class="text-accent hover:underline" onclick={() => (query = "")}>
          Clear search
        </button>
      </Notice>
    {/if}
  {:else}
    <Notice title="No batches">
      Start one with <code class="font-mono text-text">bench run</code>.
    </Notice>
  {/if}
</main>
