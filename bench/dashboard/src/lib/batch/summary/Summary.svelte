<script lang="ts">
  import type { BatchDetail } from "#lib/api/schema.ts";
  import { totalCost } from "#lib/outcome/cost.ts";
  import { runSegments } from "#lib/outcome/segments.ts";
  import { statuses } from "#lib/outcome/status.ts";
  import { count, plural } from "#lib/ui/format.ts";
  import OutcomeBar from "#lib/outcome/OutcomeBar.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Value from "#lib/ui/Value.svelte";
  import PairedScores from "./PairedScores.svelte";
  import SuiteScores from "./SuiteScores.svelte";
  import { runTime, submissions, suiteRows } from "./summary";

  let { batch, now }: { batch: BatchDetail; now: number } = $props();

  const rows = $derived(suiteRows(batch));
  const segments = $derived(runSegments(batch.runs));
  const answers = $derived(submissions(batch.runs));
  const live = $derived(batch.state === "running");
</script>

<section aria-label="Batch summary" class="border-b border-line px-6 text-xs text-dim">
  <div class="flex min-h-11 flex-wrap items-center gap-x-5 gap-y-2 py-2">
    <strong class="text-sm font-semibold text-ink">{plural(batch.runs.length, "run")}</strong>
    {#each segments as { status, size } (status)}
      <span class="flex items-center gap-1">
        <StatusMark {status} quiet /><span class="ml-1 font-medium text-ink">{count(size)}</span>{statuses[
          status
        ].word}
      </span>
    {/each}
    {#if answers}
      <span title="Correct submissions among assessed, solved flag runs">
        Submitted
        <span class="ml-1 text-ink">
          {#if answers.assessed}<Value text="{count(answers.correct)}/{count(answers.assessed)}" />{/if}
        </span>
        {#if answers.unknown}
          {count(answers.unknown)} unknown{/if}
      </span>
    {/if}
    <span class="ml-auto" title="All runs including partial spending">
      Batch cost <span class="ml-1 font-medium text-ink"><Value text={totalCost(batch.runs)} /></span>
    </span>
    <span>
      Total time <span class="ml-1 font-medium text-ink">
        <Value text={runTime(batch.runs, now, live)} />
      </span>
    </span>
  </div>

  {#if segments.length}
    <OutcomeBar {segments} total={batch.runs.length} />
  {/if}
  {#if batch.comparison}<PairedScores {rows} unread={batch.comparison.unread > 0} />{:else}<SuiteScores
      {rows}
      {now}
      {live}
    />{/if}
</section>
