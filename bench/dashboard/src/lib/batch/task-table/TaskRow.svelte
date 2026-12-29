<script lang="ts">
  import type { BatchRun, Comparison } from "#lib/api/schema.ts";
  import { mainRun, type Task } from "#lib/batch/tasks.ts";
  import { here, runPath } from "#lib/navigation/here.svelte.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import { duration, money, percent } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import AttemptLink from "./AttemptLink.svelte";
  import BaselineAttempts from "./BaselineAttempts.svelte";
  import { hidden } from "./columns";
  import type { Pointer } from "./pointer";
  import SolvedRate from "./SolvedRate.svelte";

  /** `hovered` is the attempt that the tooltip with the id `tipId` describes. */
  let {
    task,
    batch,
    repeat,
    suites,
    comparison,
    shown,
    hovered,
    tipId,
    onpoint,
    onattempt,
  }: {
    task: Task;
    batch: string;
    repeat: number;
    suites: number;
    comparison: Comparison | null;
    shown: Set<BatchRun> | null;
    hovered: BatchRun | undefined;
    tipId: string;
    onpoint: (over: boolean) => void;
    onattempt: (at: Pointer | null) => void;
  } = $props();

  const main = $derived(mainRun(task, here.view.filter, here.view.query));
</script>

<tr
  class="relative *:border-b *:border-line/60 hover:bg-hover"
  onpointerenter={() => onpoint(true)}
  onpointerleave={() => onpoint(false)}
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
  {#if comparison}
    <td class="p-0">
      {#if here.view.against}
        <BaselineAttempts {task} baseline={here.view.against} attempts={comparison.baseline[task.id] ?? []} />
      {/if}
    </td>
  {/if}
  <td class="p-0">
    <div class="flex min-h-7 flex-wrap items-center">
      {#each task.runs as run (run.attempt)}
        <AttemptLink
          {run}
          {batch}
          task={task.name}
          {repeat}
          faded={shown !== null && !shown.has(run)}
          tip={hovered === run ? tipId : undefined}
          {onattempt}
        />
      {/each}
    </div>
  </td>
  <td
    class={["px-2 py-0 text-right", hidden.repeated]}
    title="Longest stretch of repeated output, share of the run's turns"
  >
    {#if task.unread}<Unread />{:else if task.repeated}<Value text="{percent(task.repeated)}%" />{/if}
  </td>
  <td class="px-2 py-0 text-right">
    {#if task.unread}<Unread />{:else if task.turns !== null}{Math.round(task.turns)}{/if}
  </td>
  <td class={["px-2 py-0 text-right", hidden.time]}>
    {#if task.seconds !== null}<Value text={duration(task.seconds)} />{/if}
  </td>
  <td class={["px-2 py-0 text-right", hidden.cost]}>
    {#if task.usd !== undefined}<Value text={money(task.usd)} />{/if}
  </td>
  <td
    class={["px-2 py-0 text-right", hidden.down]}
    title={!task.unread && (task.outages || task.serverErrors)
      ? `Target down ${task.outages}×, 5xx ${task.serverErrors}`
      : undefined}
  >
    {#if task.unread}<Unread />{:else if task.outages}<TargetDown
        times={task.outages}
      />{:else if task.serverErrors}<span class="text-trouble">
        {task.serverErrors} × 5xx
      </span>{/if}
  </td>
  <td class="py-0 pr-6 pl-2 text-right whitespace-nowrap">
    <SolvedRate rate={task.rate} before={task.before} change={task.change} />
  </td>
</tr>
