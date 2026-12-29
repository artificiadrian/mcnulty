<script lang="ts">
  import type { BatchRun, Comparison } from "#lib/api/schema.ts";
  import RunFacts from "#lib/batch/RunFacts.svelte";
  import { groupByChange, groups, type Task } from "#lib/batch/tasks.ts";
  import { here } from "#lib/navigation/here.svelte.ts";
  import type { Sort } from "#lib/navigation/view.ts";
  import Tip from "#lib/ui/Tip.svelte";
  import { besideMark, hidden } from "./columns";
  import { atLink, type Pointer } from "./pointer";
  import SortButton from "./SortButton.svelte";
  import TaskRow from "./TaskRow.svelte";

  let {
    batch,
    tasks,
    shown,
    repeat,
    suites,
    comparison,
    pointed = $bindable(),
  }: {
    batch: string;
    tasks: Task[];
    shown: Set<BatchRun> | null;
    repeat: number;
    suites: number;
    comparison: Comparison | null;
    pointed: string | null;
  } = $props();

  const compared = $derived(comparison !== null);
  const tipId = $props.id();
  let pointer = $state.raw<Pointer | null>(null);
  const hovered = $derived(
    pointer
      ? tasks.find((task) => task.id === pointer?.task)?.runs.find((run) => run.attempt === pointer?.attempt)
      : undefined,
  );

  const beside = $derived(besideMark(repeat));
  const means = $derived(
    repeat > 1
      ? { turns: "Mean turns", time: "Mean time", cost: "Mean cost" }
      : { turns: "Turns", time: "Time", cost: "Cost" },
  );

  function direction(sort: Sort) {
    if (here.view.sort !== sort) return undefined;
    return here.view.direction === "up" ? "ascending" : "descending";
  }

  /** Tab can scroll the table itself, so the tooltip follows a focused link. */
  function scrolled() {
    pointer = pointer?.link ? atLink(pointer.link, pointer) : null;
  }

  const parts = $derived(compared ? groupByChange(tasks) : [{ name: null, tasks }]);
</script>

<svelte:window onscroll={scrolled} />

{#snippet head(sort: Sort, label: string, place: string, align: "left" | "right" = "right")}
  <th
    scope="col"
    title={sort === "cost" ? "Final charges across solved, failed and errored attempts" : undefined}
    aria-sort={direction(sort)}
    class={["font-normal", place]}
  >
    <SortButton {sort} {label} {align} />
  </th>
{/snippet}

<table class="w-full table-fixed border-separate border-spacing-0 text-xs">
  <thead class="text-left">
    <tr class="*:sticky *:top-(--table-top) *:z-20 *:border-b *:border-line *:bg-page">
      {@render head("task", "Task", "pl-4", "left")}
      {#if compared}<th scope="col" class="w-24 pl-1 font-normal text-dim">Baseline</th>{/if}
      <!-- The width holds a mark, a strip and an ending for each attempt. -->
      <th
        scope="col"
        aria-sort={direction("result")}
        style:--marks={repeat}
        class={[
          "p-0 font-normal",
          !beside.strip && "w-68",
          repeat === 1 && "w-74",
          beside.ending &&
            repeat > 1 &&
            "w-[calc(var(--marks)*(--spacing(39)))] 2xl:w-[calc(var(--marks)*(--spacing(46)))]",
          repeat === 4 && "w-96",
        ]}
      >
        <SortButton
          sort="result"
          label={compared ? "Batch attempts" : repeat > 1 ? "Attempts" : "Result"}
          align="marks"
        />
      </th>
      {@render head("repeated", "Repeated", `w-24 ${hidden.repeated}`)}
      {@render head("turns", means.turns, "w-22")}
      {@render head("time", means.time, `w-22 ${hidden.time}`)}
      {@render head("cost", means.cost, `w-22 ${hidden.cost}`)}
      {@render head("down", "Target", `w-20 ${hidden.down}`)}
      {#if compared}{@render head("change", "Solved", "w-26 pr-4")}{:else}<th
          scope="col"
          class="w-20 pr-6 text-right font-normal text-dim"
        >
          Solved
        </th>{/if}
    </tr>
  </thead>
  {#each parts as part (part.name)}
    <tbody>
      {#if part.name}
        <tr class="relative isolate">
          <!-- The name runs over the empty rest of the row, whose columns differ with the width. -->
          <th
            scope="rowgroup"
            class="h-8 py-0 pr-2 pl-6 text-left font-medium whitespace-nowrap before:absolute before:inset-0 before:-z-10 before:bg-panel"
          >
            <span class={groups[part.name].color}>{groups[part.name].label}</span>
            <span class="ml-1 font-normal text-dim">{part.tasks.length}</span>
          </th>
        </tr>
      {/if}
      {#each part.tasks as task (task.id)}
        <TaskRow
          {task}
          {batch}
          {repeat}
          {suites}
          {comparison}
          {shown}
          {hovered}
          {tipId}
          onpoint={(over) => (pointed = over ? task.id : null)}
          onattempt={(at: Pointer | null) => (pointer = at)}
        />
      {/each}
    </tbody>
  {/each}
</table>

{#if pointer && hovered}
  <Tip id={tipId} x={pointer.x} y={pointer.y}><RunFacts run={hovered} /></Tip>
{/if}
