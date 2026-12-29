<script lang="ts">
  import { askBatch, paths } from "#lib/api/client.ts";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { batchTime } from "#lib/batches/batches.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import { count, plural } from "#lib/ui/format.ts";
  import { TaskOrder } from "#lib/batch/order.svelte.ts";
  import { returnToRow } from "#lib/batch/scroll.svelte.ts";
  import { countTasks, groupTasks, matchingRuns } from "#lib/batch/tasks.ts";
  import BatchTabs from "#lib/batch/BatchTabs.svelte";
  import Comparison from "#lib/batch/comparison/Comparison.svelte";
  import ComparisonNotice from "#lib/batch/ComparisonNotice.svelte";
  import Configuration from "#lib/batch/configuration/Configuration.svelte";
  import Errors from "#lib/batch/errors/Errors.svelte";
  import LiveRun from "#lib/batch/LiveRun.svelte";
  import RunChart from "#lib/batch/RunChart.svelte";
  import Summary from "#lib/batch/summary/Summary.svelte";
  import TaskFilters from "#lib/batch/TaskFilters.svelte";
  import TaskTable from "#lib/batch/task-table/TaskTable.svelte";
  import Notice from "#lib/ui/Notice.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import { invalidate } from "$app/navigation";
  import { untrack } from "svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();

  const batch = $derived(data.batch);
  // Each answer is a new object, so whatever must outlast an answer depends on this name alone.
  const name = $derived(batch.name);
  const live = $derived(batch.state === "running");
  const section = $derived(here.view.section);
  const against = $derived(section === "compare" ? here.view.against : null);
  const missing = $derived(against !== null && !batch.comparison);
  /** How many timelines of the batch the server still reads. */
  const unread = $derived(batch.runs.filter((run) => !run.read).length);
  const clock = new Clock(() => live);
  poll(
    () => data.address,
    () =>
      live || unread || batch.comparison?.unread || batch.comparison?.running
        ? 1000
        : missing || askBatch.stale(data.address)
          ? 2000
          : 15_000,
  );

  // The list of batches is asked for less often, so it can lag behind the open batch.
  const listed = $derived(data.batches.find((other) => other.name === name)?.state);
  $effect(() => {
    if (listed && listed !== batch.state) void invalidate(paths.batches);
  });

  const tasks = $derived(groupTasks(batch));
  const order = new TaskOrder({
    get tasks() {
      return tasks;
    },
    get batch() {
      return name;
    },
    get against() {
      return against;
    },
    get missing() {
      return missing;
    },
  });
  const shown = $derived(matchingRuns(order.rows, here.view));

  /** Open at first while a batch runs. Its end must not close the timeline under the reader. */
  let timeline = $derived.by(() => {
    void name;
    return untrack(() => live);
  });

  let pointed = $state<string | null>(null);

  returnToRow();

  const runs = $derived(batch.runs);
  const errors = $derived(runs.filter((run) => run.status === "error"));
  const running = $derived(runs.find((run) => run.status === "running"));
  const repeat = $derived(Math.max(1, ...runs.map((run) => run.attempt)));
</script>

<svelte:head><title>{batchTime(batch.name)}, McNulty Bench</title></svelte:head>

<main class={["[--view-top:calc(var(--header)+(--spacing(10)))]", section !== "errors" && "pb-16"]}>
  <h1 class="sr-only">{batch.settings?.name || batchTime(name)}</h1>
  <BatchTabs batch={name} state={batch.state} errors={errors.length} />
  {#if section === "errors"}
    <Errors batch={name} {errors} />
  {:else if section === "configuration"}
    <Configuration {batch} />
  {:else}
    {#if section === "compare"}<ComparisonNotice {against} comparison={batch.comparison} />{/if}
    <Summary {batch} now={clock.now} />
    {#if batch.comparison}<Comparison comparison={batch.comparison} />{/if}
    {#if !missing}
      <details bind:open={timeline} class="border-b border-line bg-panel px-6">
        <summary class="cursor-pointer py-2 text-xs">
          Run timeline
          {#if unread}
            <span role="status" class="ml-3 text-dim">
              {count(runs.length - unread)} of {plural(runs.length, "timeline")} read
            </span>
          {/if}
        </summary>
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
            stale={order.stale}
            onupdate={() => order.update()}
          />
        </div>
        {#if order.rows.length}
          <TaskTable
            batch={batch.name}
            tasks={order.rows}
            {shown}
            {repeat}
            suites={batch.scores.length}
            comparison={batch.comparison}
            bind:pointed
          />
        {:else}
          <Notice title={tasks.length ? "No matching tasks" : "No tasks"}>
            {#if tasks.length}
              <TextButton tone="accent" onclick={() => void setView({ filter: "all", query: "" })}>
                Show {plural(tasks.length, "task")}
              </TextButton>
            {/if}
          </Notice>
        {/if}
      </section>
    {/if}
  {/if}
</main>
