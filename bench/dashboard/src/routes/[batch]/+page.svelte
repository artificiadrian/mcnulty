<script module lang="ts">
  import { SvelteMap } from "svelte/reactivity";

  /** Where the reader left each batch, so the link back from a run returns to the same row. */
  const places = new SvelteMap<string, number>();
</script>

<script lang="ts">
  import { askBatch } from "#lib/api/client.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import { batchTime } from "#lib/ui/format.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import ErrorSummary from "#lib/batch/ErrorSummary.svelte";
  import LiveRun from "#lib/batch/LiveRun.svelte";
  import Notice from "#lib/ui/Notice.svelte";
  import RunChart from "#lib/batch/RunChart.svelte";
  import BatchSummary from "#lib/batch/BatchSummary.svelte";
  import TaskFilters from "#lib/batch/TaskFilters.svelte";
  import TaskTable from "#lib/batch/TaskTable.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { arrange, countTasks, groupTasks, runMatch } from "#lib/batch/tasks.ts";
  import { afterNavigate, beforeNavigate } from "$app/navigation";
  import { untrack } from "svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();

  const batch = $derived(data.batch);
  // Each answer is a new object, so whatever must outlast an answer depends on this name alone.
  const name = $derived(batch.name);
  const live = $derived(batch.live);
  const missing = $derived(here.view.against && !batch.comparison);
  const clock = new Clock(() => live);
  poll(
    () => data.address,
    () =>
      live || batch.comparison?.running ? 1000 : missing || askBatch.stale(data.address) ? 2000 : 15_000,
  );

  const tasks = $derived(groupTasks(batch));
  const byId = $derived(new Map(tasks.map((task) => [task.id, task])));

  const against = $derived(here.view.against);

  const filter = $derived(here.view.filter);
  const query = $derived(here.view.query);
  const sort = $derived(here.view.sort);
  const direction = $derived(here.view.direction);
  const view = $derived({ filter, query, sort, direction });
  const proposed = $derived(arrange(tasks, view));
  let updates = $state(0);

  // New results must not move rows under the reader, so only the reader's own choices and another batch or
  // baseline arrange the list again.
  const order = $derived.by(() => {
    void [name, against, missing, view, updates];
    return untrack(() => proposed);
  });
  const stale = $derived(proposed.join() !== order.join());
  const rows = $derived(order.flatMap((id) => byId.get(id) ?? []));
  const shown = $derived.by(() => {
    if (filter === "all" && !query) return null;
    const match = runMatch(filter, query);
    return new Set(rows.flatMap((task) => task.runs.filter(match)));
  });

  let pointed = $state<string | null>(null);
  /** The filter bar wraps when its chips do not fit, and the table's header sticks below it. */
  let filtersHeight = $state(44);

  beforeNavigate(({ from }) => {
    if (from) places.set(from.url.pathname, scrollY);
  });

  afterNavigate(({ type, from }) => {
    const place = places.get(location.pathname);
    if (type !== "link" || !from?.params?.attempt || !place) return;
    // The table can still grow in the first frames after the page appears.
    let tries = 0;
    const restore = () => {
      scrollTo(0, place);
      if (scrollY < place - 1 && ++tries < 10) requestAnimationFrame(restore);
    };
    restore();
  });

  const runs = $derived(batch.runs);
  const running = $derived(runs.find((run) => run.status === "running"));
  const repeat = $derived(Math.max(1, ...runs.map((run) => run.attempt)));
</script>

<svelte:head><title>{batchTime(batch.name)}, McNulty Bench</title></svelte:head>

<main class="pb-16">
  {#if missing}
    <div role="status" class="flex items-center gap-3 border-b border-line bg-panel px-6 py-2 text-xs">
      <strong class="font-medium text-ink">Baseline unavailable</strong>
      <span class="min-w-0 truncate text-dim">{against}</span>
      <span class="shrink-0">Choose another baseline above or</span>
      <button
        type="button"
        class="shrink-0 text-accent underline"
        onclick={() => void setView({ against: null })}
      >
        Remove baseline
      </button>
    </div>
  {:else if batch.comparison?.running}
    <p role="status" class="border-b border-line bg-panel px-6 py-1 text-xs text-text">
      <strong class="font-semibold text-ink">Provisional comparison</strong> · {batch.comparison.running} running
    </p>
  {/if}
  <BatchSummary {batch} now={clock.now} />
  {#if !missing}
    <section aria-label="Runs" class={["border-b border-line bg-panel px-6 pb-2", !live && "pt-3"]}>
      {#if live}
        <div class="flex h-9 items-center justify-between gap-6 text-xs">
          <LiveRun batch={batch.name} run={running} now={clock.now} />
        </div>
      {/if}
      <RunChart batch={batch.name} {runs} {shown} {pointed} />
    </section>

    <ErrorSummary {runs} />

    <section aria-label="Tasks" style:--table-top="calc(var(--header) + {filtersHeight}px)">
      <div class="sticky top-(--header) z-20 bg-page px-6" bind:offsetHeight={filtersHeight}>
        <TaskFilters
          counts={countTasks(tasks)}
          matched={shown?.size}
          compared={batch.comparison !== null}
          {stale}
          onupdate={() => (updates += 1)}
        />
      </div>
      {#if rows.length}
        <TaskTable
          batch={batch.name}
          tasks={rows}
          {shown}
          {repeat}
          suites={batch.scores.length}
          comparison={batch.comparison}
          bind:pointed
        />
      {:else}
        <Notice title={tasks.length ? "No matching tasks" : "No tasks"}>
          {#if tasks.length}
            <button
              type="button"
              class="text-accent hover:underline"
              onclick={() => void setView({ filter: "all", query: "" })}
            >
              Show all {tasks.length} tasks
            </button>
          {/if}
        </Notice>
      {/if}
    </section>
  {/if}
</main>
