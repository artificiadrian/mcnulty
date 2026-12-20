<script lang="ts">
  import { limits, plural } from "../ui/format";
  import type { BatchSummary } from "../api/schema";
  import Value from "../ui/Value.svelte";

  /** Run pages also need the batch context shown in the summary on batch pages. */
  let { batch, run = false }: { batch: BatchSummary; run?: boolean } = $props();

  const { scores, settings } = $derived(batch);
  const tasks = $derived(scores.reduce((sum, score) => sum + score.tasks, 0));
</script>

<div class="ml-auto flex shrink-0 items-center gap-6 text-xs text-dim 2xl:gap-8">
  {#if run}
    {#if batch.live}
      <span class="flex items-center gap-2 text-accent">
        <span class="size-2 rounded-full bg-accent"></span>Running
      </span>
    {:else if batch.stopped}
      <span>Stopped early</span>
    {/if}
    {#if scores.length}
      <span
        class="max-xl:hidden"
        title={scores.map(({ suite, tasks }) => `${suite} ${plural(tasks, "task")}`).join("\n")}
      >
        {scores.length === 1 ? scores[0]?.suite : plural(scores.length, "suite")}, {plural(tasks, "task")}
      </span>
    {/if}
  {/if}
  {#if settings}
    <span class="flex items-center gap-2 max-xl:hidden">
      Image <span class="max-w-40 truncate font-mono text-text" title={settings.image}>
        {settings.image}
      </span>
    </span>
    <span class="flex items-center gap-2">
      Limits per run <span class="text-text"><Value text={limits(settings)} /></span>
    </span>
  {/if}
</div>
