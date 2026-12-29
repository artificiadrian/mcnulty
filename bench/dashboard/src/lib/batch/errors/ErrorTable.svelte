<script lang="ts">
  import type { BatchRun } from "#lib/api/schema.ts";
  import { runPath } from "#lib/navigation/here.svelte.ts";
  import { runCost, totalCost } from "#lib/outcome/cost.ts";
  import { gradeNote, resultText } from "#lib/outcome/status.ts";
  import { duration, plural } from "#lib/ui/format.ts";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { attemptId } from "./errors";

  /** Errored runs with the text of each error. Without a `cause` they are those of all causes. */
  let { batch, runs, cause }: { batch: string; runs: BatchRun[]; cause: string | undefined } = $props();
</script>

<div class="flex items-center gap-3 border-b border-line px-6 py-3">
  <StatusMark status="error" quiet />
  <h2 class="min-w-0 flex-1 truncate font-medium text-ink" title={cause}>
    {cause ?? "Errored runs"}
  </h2>
  <span class="shrink-0 text-xs text-dim">{plural(runs.length, "run")} excluded from score</span>
  <span class="shrink-0 text-xs">Cost <Value text={totalCost(runs)} /></span>
</div>
<table class="w-full table-fixed text-left text-xs" aria-label="Error details">
  <thead class="sticky top-(--view-top) z-20 bg-page text-dim">
    <tr class="h-8 border-b border-line *:font-normal">
      <th scope="col" class="w-60 pl-6 xl:w-80">Task</th>
      <th scope="col" class="w-14 text-center">Attempt</th>
      <th scope="col" class="pl-4">Error detail</th>
      <th scope="col" class="w-16 text-right">Time</th>
      <th scope="col" class="w-24 pr-6 text-right">Cost</th>
    </tr>
  </thead>
  <tbody>
    {#each runs as run (attemptId(run))}
      <tr class="relative border-b border-line/60 hover:bg-hover">
        <th scope="row" class="py-2 pl-6 text-left font-normal">
          <a
            class="block font-mono wrap-anywhere text-ink after:absolute after:inset-0 hover:underline"
            href={runPath(batch, run)}
          >
            {run.task}
          </a>
        </th>
        <td class="text-center">{run.attempt}</td>
        <td class="py-2 pl-4">
          <p class="relative z-10 line-clamp-2 w-fit wrap-anywhere" title={resultText(run)}>
            {resultText(run) || "No error detail"}
          </p>
          {#if gradeNote(run)}<p class="text-dim">{gradeNote(run)}</p>{/if}
        </td>
        <td class="text-right"><Value text={duration(run.seconds)} /></td>
        <td class="pr-6 text-right"><Value text={runCost(run)} /></td>
      </tr>
    {/each}
  </tbody>
</table>
