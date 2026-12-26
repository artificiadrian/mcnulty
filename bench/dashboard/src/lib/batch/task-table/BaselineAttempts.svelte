<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import type { Task } from "#lib/batch/tasks.ts";
  import { runPath } from "#lib/navigation/here.svelte.ts";
  import { statuses } from "#lib/outcome/status.ts";
  import StatusMark from "#lib/outcome/StatusMark.svelte";

  /** The attempts that the batch named `baseline` made at the same task. */
  let {
    task,
    baseline,
    attempts,
  }: { task: Task; baseline: string; attempts: Comparison["baseline"][string] } = $props();
</script>

<div class="flex flex-wrap items-center text-dim">
  {#each attempts as { attempt, status } (attempt)}
    <a
      href={runPath(baseline, { task: task.id, attempt }, { against: null, section: "results" })}
      aria-label="{task.name}, baseline attempt {attempt}, {statuses[status].word.toLowerCase()}"
      title="Baseline attempt {attempt} · {statuses[status].word}"
      class="relative z-10 flex h-6 items-center rounded-sm px-1 hover:bg-edge/70 hover:text-ink"
    >
      <StatusMark {status} />
    </a>
  {/each}
</div>
