<script module lang="ts">
  import { SvelteMap } from "svelte/reactivity";

  /** Where the reader left each batch, so the link back from a run returns to the same row. */
  const places = new SvelteMap<string, number>();
</script>

<script lang="ts">
  import { askBatch, paths } from "#lib/api/client.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import { batchTime, batchStates } from "#lib/batches/batches.ts";
  import { plural } from "#lib/ui/format.ts";
  import { sections } from "#lib/navigation/view.ts";
  import { batchPath, here, setView } from "#lib/navigation/here.svelte.ts";
  import Errors from "#lib/batch/errors/Errors.svelte";
  import Configuration from "#lib/batch/configuration/Configuration.svelte";
  import LiveRun from "#lib/batch/LiveRun.svelte";
  import Notice from "#lib/ui/Notice.svelte";
  import RunChart from "#lib/batch/RunChart.svelte";
  import BaselineSelect from "#lib/batch/BaselineSelect.svelte";
  import Summary from "#lib/batch/summary/Summary.svelte";
  import TaskFilters from "#lib/batch/TaskFilters.svelte";
  import TaskTable from "#lib/batch/task-table/TaskTable.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { arrange, countTasks, groupTasks, runMatch, stableOrder } from "#lib/batch/tasks.ts";
  import { afterNavigate, beforeNavigate, invalidate } from "$app/navigation";
  import { untrack } from "svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();

  const batch = $derived(data.batch);
  // Each answer is a new object, so whatever must outlast an answer depends on this name alone.
  const name = $derived(batch.name);
  const live = $derived(batch.state === "running");
  const section = $derived(here.view.section);
  const against = $derived(section === "compare" ? here.view.against : null);
  const missing = $derived(against && !batch.comparison);
  const clock = new Clock(() => live);
  poll(
    () => data.address,
    () =>
      live || batch.comparison?.running ? 1000 : missing || askBatch.stale(data.address) ? 2000 : 15_000,
  );

  // The list of batches is asked for less often, so it can lag behind the open batch.
  const listed = $derived(data.batches.find((other) => other.name === name)?.state);
  $effect(() => {
    if (listed && listed !== batch.state) void invalidate(paths.batches);
  });

  const tasks = $derived(groupTasks(batch));
  const byId = $derived(new Map(tasks.map((task) => [task.id, task])));

  const errors = $derived(batch.runs.filter((run) => run.status === "error"));

  const filter = $derived(here.view.filter);
  const query = $derived(here.view.query);
  const sort = $derived(here.view.sort);
  const direction = $derived(here.view.direction);
  const view = $derived({ filter, query, sort, direction });
  const proposed = $derived(arrange(tasks, view));
  let updates = $state(0);

  // New results must not move rows under the reader, so only the reader's own choices and another batch or
  // baseline arrange the list again.
  let order = $derived.by(() => {
    void [name, against, missing, view, updates];
    return untrack(() => proposed);
  });
  $effect.pre(() => {
    const next = proposed;
    const displayed = untrack(() => order);
    if (displayed !== next) order = stableOrder(displayed, next);
  });
  const stale = $derived(order.some((id, i) => id !== proposed[i]));
  const rows = $derived(order.flatMap((id) => byId.get(id) ?? []));
  const shown = $derived.by(() => {
    if (filter === "all" && !query) return null;
    const match = runMatch(filter, query);
    return new Set(rows.flatMap((task) => task.runs.filter(match)));
  });

  /** Open at first while a batch runs. Its end must not close the timeline under the reader. */
  let timeline = $derived.by(() => {
    void name;
    return untrack(() => live);
  });

  let pointed = $state<string | null>(null);

  beforeNavigate(({ from, to }) => {
    if (from && to?.params?.attempt) places.set(from.url.pathname + from.url.search, scrollY);
  });

  afterNavigate(({ type, from }) => {
    const place = places.get(location.pathname + location.search);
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

<main class={["[--view-top:calc(var(--header)+(--spacing(10)))]", section !== "errors" && "pb-16"]}>
  <h1 class="sr-only">{batch.settings?.name || batchTime(name)}</h1>
  <nav
    aria-label="Batch views"
    class="sticky top-(--header) z-30 flex h-10 items-center gap-6 border-b border-line bg-page px-6 text-sm"
  >
    {#each sections as item (item)}
      <a
        href={batchPath(name, { section: item })}
        aria-current={section === item ? "page" : undefined}
        class={[
          "flex h-full items-center gap-2 border-b-2 font-medium",
          section === item ? "border-accent text-ink" : "border-transparent text-dim hover:text-ink",
        ]}
      >
        {item[0]?.toUpperCase()}{item.slice(1)}
        {#if item === "errors"}<span class={["text-xs", errors.length && "text-errored"]}>
            {errors.length}
          </span>{/if}
      </a>
    {/each}
    {#if section === "compare"}
      <div class="ml-auto flex min-w-0 items-center gap-2">
        <BaselineSelect batch={name} />
      </div>
    {/if}
    <span class={["shrink-0 text-xs text-dim", section !== "compare" && "ml-auto"]}>
      {batchStates[batch.state]}
    </span>
  </nav>
  {#if section === "errors"}
    <Errors batch={name} {errors} />
  {:else if section === "configuration"}
    <Configuration {batch} />
  {:else}
    {#if section === "compare" && !against}
      <p class="border-b border-line bg-panel px-6 py-3 text-sm text-ink">
        Choose a baseline above to compare shared tasks
      </p>
    {/if}
    {#if missing}
      <div role="status" class="flex items-center gap-3 border-b border-line bg-panel px-6 py-2 text-xs">
        <strong class="font-medium text-ink">Baseline unavailable</strong>
        <span class="min-w-0 truncate text-dim">{against}</span>
        <span class="shrink-0">Choose another baseline above or</span>
        <button
          type="button"
          class="shrink-0 text-accent underline"
          onclick={() => void setView({ against: null, section: "results" })}
        >
          Remove baseline
        </button>
      </div>
    {:else if batch.comparison?.running}
      <p role="status" class="border-b border-line bg-panel px-6 py-1 text-xs text-text">
        <strong class="font-semibold text-ink">Provisional comparison</strong> · {batch.comparison.running} running
      </p>
    {/if}
    <Summary {batch} now={clock.now} />
    {#if !missing}
      <details bind:open={timeline} class="border-b border-line bg-panel px-6">
        <summary class="cursor-pointer py-2 text-xs">Run timeline</summary>
        <div class="pb-2">
          {#if live}<LiveRun batch={name} run={running} now={clock.now} />{/if}
          <RunChart batch={name} {runs} {shown} {pointed} />
        </div>
      </details>
      <section aria-label="Tasks" class="[--table-top:calc(var(--view-top)+(--spacing(12)))]">
        <div class="sticky top-(--view-top) z-20 bg-page px-6">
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
                Show {plural(tasks.length, "task")}
              </button>
            {/if}
          </Notice>
        {/if}
      </section>
    {/if}
  {/if}
</main>
