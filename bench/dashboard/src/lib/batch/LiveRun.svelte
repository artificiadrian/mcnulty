<script lang="ts">
  import { clock, plural } from "#lib/ui/format.ts";
  import { runCost } from "#lib/outcome/cost.ts";
  import { splitTask } from "#lib/outcome/task.ts";
  import { runPath } from "#lib/navigation/here.svelte.ts";
  import type { BatchRun } from "#lib/api/schema.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Value from "#lib/ui/Value.svelte";
  import Strip from "./Strip.svelte";

  let { batch, run, now }: { batch: string; run: BatchRun | undefined; now: number } = $props();
</script>

{#if run}
  <a href={runPath(batch, run)} class="group flex h-9 min-w-0 items-center gap-x-4 text-xs">
    <StatusMark status="running" quiet />
    <span class="-ml-2 truncate">
      <span class="text-accent">Running</span>
      {#if run.read && run.observation}<span class="ml-1 text-solved">Flag observed</span>{/if}
      <span class="ml-1 font-medium text-ink group-hover:underline">{splitTask(run.task).name}</span>
    </span>
    <span class="shrink-0 text-dim">Attempt {run.attempt}</span>
    {#if run.read}
      <span class="w-14 shrink-0 text-text">Turn {run.turns}</span>
      <span class="w-10 shrink-0 text-text"><Value text={clock(now - (run.started ?? now))} /></span>
      <span class="w-16 shrink-0 text-text"><Value text={runCost(run)} /></span>
      <span class="w-20 shrink-0 text-text">{plural(run.requests, "request")}</span>
      <span class="w-20 shrink-0"><Strip {run} /></span>
    {:else}
      <span class="w-80 shrink-0"><Unread wide /></span>
    {/if}
  </a>
{:else}
  <p class="flex h-9 items-center text-xs text-dim">Starting the next run</p>
{/if}
