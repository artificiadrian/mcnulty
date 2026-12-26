<script lang="ts">
  import { statuses } from "#lib/outcome/status.ts";
  import ArrowDownRight from "@lucide/svelte/icons/arrow-down-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import { duration, money, percent } from "#lib/ui/format.ts";
  import { here, runPath, setView } from "#lib/navigation/here.svelte.ts";
  import type { Comparison, Run } from "#lib/api/schema.ts";
  import { endingOf, groupByChange, groups, mainRun, type Task } from "#lib/batch/tasks.ts";
  import { type Sort, sorts } from "#lib/navigation/view.ts";
  import RunFacts from "#lib/batch/RunFacts.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Strip from "#lib/batch/Strip.svelte";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import Tip from "#lib/ui/Tip.svelte";
  import Value from "#lib/ui/Value.svelte";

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
    shown: Set<Run> | null;
    repeat: number;
    suites: number;
    comparison: Comparison | null;
    pointed: string | null;
  } = $props();

  const compared = $derived(comparison !== null);
  const tipId = $props.id();
  /** Where the tooltip points. `link` is set when the keyboard brought it there. */
  let pointer = $state.raw<{
    task: string;
    attempt: number;
    x: number;
    y: number;
    link?: HTMLElement;
  } | null>(null);
  const hovered = $derived(
    pointer &&
      tasks.find((task) => task.id === pointer?.task)?.runs.find((run) => run.attempt === pointer?.attempt),
  );

  const strips = $derived(repeat <= 4);
  // Four attempts with their endings would crowd out the other columns.
  const labelled = $derived(repeat <= 3);
  const means = $derived(
    repeat > 1
      ? { turns: "Mean turns", time: "Mean time", cost: "Mean cost" }
      : { turns: "Turns", time: "Time", cost: "Cost" },
  );

  function sortBy(sort: Sort) {
    const { sort: current, direction } = here.view;
    const turned = direction === "up" ? "down" : "up";
    void setView({ sort, direction: sort === current ? turned : sorts[sort] });
  }

  function direction(sort: Sort) {
    if (here.view.sort !== sort) return undefined;
    return here.view.direction === "up" ? "ascending" : "descending";
  }

  function hover(event: PointerEvent, run: Run) {
    if (event.pointerType === "mouse")
      pointer = { task: run.task, attempt: run.attempt, x: event.clientX, y: event.clientY };
  }

  function focus(link: HTMLElement, { task, attempt }: Pick<Run, "task" | "attempt">) {
    const { left, bottom } = link.getBoundingClientRect();
    pointer = { task, attempt, x: left, y: bottom, link };
  }

  /** Tab can scroll the table itself, so the tooltip follows a focused link. */
  function scrolled() {
    if (pointer?.link) focus(pointer.link, pointer);
    else pointer = null;
  }

  const parts = $derived(compared ? groupByChange(tasks) : [{ name: null, tasks }]);
</script>

<svelte:window onscroll={scrolled} />

{#snippet sorter(sort: Sort, label: string, place: string)}
  {@const active = here.view.sort === sort}
  <button
    type="button"
    onclick={() => sortBy(sort)}
    class={[
      "flex h-7 w-full items-center gap-1 whitespace-nowrap -outline-offset-2 hover:text-ink",
      active ? "text-ink" : "text-dim",
      place,
    ]}
  >
    {label}
    <ChevronDown
      class={["size-3 shrink-0", !active && "hidden", here.view.direction === "up" && "rotate-180"]}
      strokeWidth={2.5}
    />
  </button>
{/snippet}

{#snippet head(sort: Sort, label: string, place: string, right = false)}
  <th
    scope="col"
    title={sort === "cost" ? "Final charges across solved, failed and errored attempts" : undefined}
    aria-sort={direction(sort)}
    class={["font-normal", place]}
  >
    {@render sorter(sort, label, right ? "flex-row-reverse px-2" : "px-2")}
  </th>
{/snippet}

{#snippet attempts(task: Task)}
  {#each task.runs as run (run.attempt)}
    {@const ending = endingOf(run)}
    <a
      href={runPath(batch, run)}
      aria-label="{task.name}, attempt {run.attempt}, {statuses[run.status].word.toLowerCase()}{ending
        ? `, ${ending.toLowerCase()}`
        : ''}"
      aria-describedby={hovered === run ? tipId : undefined}
      onfocus={(event) => focus(event.currentTarget, run)}
      onblur={() => (pointer = null)}
      onkeydown={(event) => {
        if (event.key === "Escape") pointer = null;
      }}
      onpointermove={(event) => hover(event, run)}
      onpointerleave={() => (pointer = null)}
      class={[
        "relative z-10 flex h-6 min-w-0 items-center gap-1 rounded-sm px-1 hover:bg-edge/70",
        strips && "flex-1",
        shown && !shown.has(run) && "opacity-50 hover:opacity-100 focus-visible:opacity-100",
      ]}
    >
      <StatusMark status={run.status} />
      {#if labelled}
        <span class="min-w-0 flex-1 truncate text-dim" title={ending ?? undefined}>
          {ending}
        </span>
      {/if}
      {#if strips}
        <span class={["shrink-0", repeat === 1 ? "w-40" : "w-10 2xl:w-16"]}><Strip {run} /></span>
      {/if}
    </a>
  {/each}
{/snippet}

<table class="w-full table-fixed border-separate border-spacing-0 text-xs">
  <thead class="text-left">
    <tr class="*:sticky *:top-(--table-top) *:z-20 *:border-b *:border-line *:bg-page">
      {@render head("task", "Task", "pl-4")}
      {#if compared}<th scope="col" class="w-24 pl-1 font-normal text-dim">Baseline</th>{/if}
      <!-- The width holds a mark, a strip and an ending for each attempt. -->
      <th
        scope="col"
        aria-sort={direction("result")}
        style:--marks={repeat}
        class={[
          "p-0 font-normal",
          !strips && "w-68",
          repeat === 1 && "w-74",
          labelled &&
            repeat > 1 &&
            "w-[calc(var(--marks)*(--spacing(39)))] 2xl:w-[calc(var(--marks)*(--spacing(46)))]",
          repeat === 4 && "w-96",
        ]}
      >
        {@render sorter("result", compared ? "Batch attempts" : repeat > 1 ? "Attempts" : "Result", "px-1")}
      </th>
      {@render head("repeated", "Repeated", "w-24 max-xl:hidden", true)}
      {@render head("turns", means.turns, "w-22", true)}
      {@render head("time", means.time, "w-22 max-2xl:hidden", true)}
      {@render head("cost", means.cost, "w-22 max-xl:hidden", true)}
      {@render head("down", "Target", "w-20 max-xl:hidden", true)}
      {#if compared}{@render head("change", "Solved", "w-26 pr-4", true)}{:else}<th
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
        {@const main = mainRun(task, here.view.filter, here.view.query)}
        {@const moved = task.change}
        <tr
          class="relative *:border-b *:border-line/60 hover:bg-hover"
          onpointerenter={() => (pointed = task.id)}
          onpointerleave={() => (pointed = null)}
        >
          <th scope="row" class="py-0 pr-2 pl-6 text-left font-normal">
            {#if main}
              <a
                href={runPath(batch, main)}
                title={task.id}
                aria-label={task.id}
                class="group flex font-mono text-xs text-ink after:absolute after:inset-0 focus-visible:block focus-visible:wrap-anywhere"
              >
                <span class="min-w-0 truncate group-focus-visible:whitespace-normal">
                  {#if suites > 1}<span class="text-dim">{task.suite}/</span>{/if}{task.name.slice(0, -7)}
                </span><span class="shrink-0">{task.name.slice(-7)}</span>
              </a>
            {/if}
          </th>
          {#if compared}
            <td class="p-0">
              {#if here.view.against && comparison}
                {@const baseline = here.view.against}
                <div class="flex flex-wrap items-center text-dim">
                  {#each comparison.baseline[task.id] ?? [] as attempt (attempt.attempt)}
                    <a
                      href={runPath(
                        baseline,
                        { task: task.id, attempt: attempt.attempt },
                        { against: null, section: "results" },
                      )}
                      aria-label="{task.name}, baseline attempt {attempt.attempt}, {statuses[
                        attempt.status
                      ].word.toLowerCase()}"
                      title="Baseline attempt {attempt.attempt} · {statuses[attempt.status].word}"
                      class="relative z-10 flex h-6 items-center rounded-sm px-1 hover:bg-edge/70 hover:text-ink"
                    >
                      <StatusMark status={attempt.status} />
                    </a>
                  {/each}
                </div>
              {/if}
            </td>
          {/if}
          <td class="p-0">
            <div class="flex min-h-7 flex-wrap items-center">{@render attempts(task)}</div>
          </td>
          <td
            class="px-2 py-0 text-right max-xl:hidden"
            title="Longest stretch of repeated output, share of the run's turns"
          >
            {#if task.repeated}<Value text="{percent(task.repeated)}%" />{/if}
          </td>
          <td class="px-2 py-0 text-right">
            {task.turns === null ? "" : Math.round(task.turns)}
          </td>
          <td class="px-2 py-0 text-right max-2xl:hidden">
            {#if task.seconds !== null}<Value text={duration(task.seconds)} />{/if}
          </td>
          <td class="px-2 py-0 text-right max-xl:hidden">
            {#if task.usd !== undefined}<Value text={money(task.usd)} />{/if}
          </td>
          <td
            class="px-2 py-0 text-right max-xl:hidden"
            title={task.outages || task.serverErrors
              ? `Target down ${task.outages}×, 5xx ${task.serverErrors}`
              : undefined}
          >
            {#if task.outages}<TargetDown times={task.outages} />{:else if task.serverErrors}<span
                class="text-trouble"
              >
                {task.serverErrors} × 5xx
              </span>{/if}
          </td>
          <td class="py-0 pr-6 pl-2 text-right whitespace-nowrap">
            {#if moved}
              <span class="text-dim"><Value text={percent(task.before ?? 0)} /></span>
              {#if moved > 0}<ArrowUpRight
                  class="inline size-3 text-solved"
                  strokeWidth={2.5}
                />{:else}<ArrowDownRight class="inline size-3 text-failed" strokeWidth={2.5} />{/if}
              <span class="text-ink"><Value text="{percent(task.rate ?? 0)}%" /></span>
            {:else if task.rate !== null}
              <span class="text-dim"><Value text="{percent(task.rate ?? 0)}%" /></span>
            {/if}
          </td>
        </tr>
      {/each}
    </tbody>
  {/each}
</table>

{#if pointer && hovered}
  <Tip id={tipId} x={pointer.x} y={pointer.y}><RunFacts run={hovered} /></Tip>
{/if}
