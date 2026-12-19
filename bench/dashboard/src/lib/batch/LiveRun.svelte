<script lang="ts">
  import { clock, money, plural, splitTask } from "../ui/format";
  import { resolve } from "$app/paths";
  import { search } from "../navigation/here.svelte";
  import type { Run } from "../api/schema";
  import StatusMark from "../ui/StatusMark.svelte";
  import Value from "../ui/Value.svelte";
  import Strip from "./Strip.svelte";

  let { batch, run, now }: { batch: string; run: Run | undefined; now: number } = $props();
</script>

{#if run}
  <a
    href={resolve(`/[batch]/[...task]/[attempt=attempt]${search()}`, {
      batch,
      task: run.task,
      attempt: run.attempt,
    })}
    class="group flex h-9 min-w-0 items-center gap-x-4 text-xs"
  >
    <StatusMark status="running" quiet />
    <span class="-ml-2 truncate">
      <span class="text-accent">Running</span>
      {#if run.observation}<span class="ml-1 text-solved">Flag observed</span>{/if}
      <span class="ml-1 font-medium text-ink group-hover:underline">{splitTask(run.task).name}</span>
    </span>
    <span class="shrink-0 text-dim">Attempt {run.attempt}</span>
    <span class="w-14 shrink-0 text-text">Turn {run.turns}</span>
    <span class="w-10 shrink-0 text-text"><Value text={clock(now - (run.started ?? now))} /></span>
    <span class="w-16 shrink-0 text-text"><Value text={money(run.usd, run.spent)} /></span>
    <span class="w-20 shrink-0 text-text">{plural(run.requests, "request")}</span>
    <Strip {run} class="h-4 w-20" />
  </a>
{:else}
  <p class="flex h-9 items-center text-xs text-dim">Starting the next run</p>
{/if}
