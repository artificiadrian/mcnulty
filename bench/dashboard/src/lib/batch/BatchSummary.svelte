<script lang="ts">
  import type { BatchDetail, Run } from "../api/schema";
  import { count, duration, money, percent, plural, signed, totalCost } from "../ui/format";
  import { statuses } from "../ui/status";
  import StatusMark from "../ui/StatusMark.svelte";
  import Value from "../ui/Value.svelte";
  import { runSegments, submissions, suiteRows } from "./tasks";
  import ComparisonDetails from "./ComparisonDetails.svelte";

  let { batch, now }: { batch: BatchDetail; now: number } = $props();

  const rows = $derived(suiteRows(batch));
  const segments = $derived(runSegments(batch.runs));
  const answers = $derived(submissions(batch.runs));
  const comparison = $derived(batch.comparison);

  function elapsed(runs: Run[]) {
    return duration(
      runs.reduce(
        (sum, run) =>
          sum +
          run.seconds +
          (run.status === "running" && run.started !== null ? Math.max(0, now - run.started) / 1000 : 0),
        0,
      ),
    );
  }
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
      Total time <span class="ml-1 font-medium text-ink"><Value text={elapsed(batch.runs)} /></span>
    </span>
  </div>

  {#if segments.length}
    <svg aria-hidden="true" class="h-1 w-full rounded-xs">
      {#each segments as { status, start, size } (status)}
        <rect
          x="{(100 * start) / batch.runs.length}%"
          width="{(100 * size) / batch.runs.length}%"
          height="100%"
          class={["fill-current stroke-page", statuses[status].color]}
        />
      {/each}
    </svg>
  {/if}
  <table
    class="my-2 w-full text-right whitespace-nowrap"
    aria-label={comparison ? "Paired scores" : "Suite scores"}
  >
    <thead>
      <tr class="h-6 *:font-normal">
        <th scope="col" class="text-left">Suite</th>
        {#if comparison}
          <th scope="col">Paired tasks</th>
          <th scope="col">Baseline</th>
          <th scope="col">Batch</th>
          <th
            scope="col"
            title="Batch minus baseline in percentage points, with standard error over paired tasks"
          >
            Change ± SE
          </th>
          <th scope="col">Scored runs</th>
        {:else}
          <th scope="col" title="Mean pass rate and standard error over scored tasks">Score ± SE</th>
          <th scope="col">Scored tasks</th>
          <th scope="col">Runs</th>
          <th scope="col">Solved</th>
          <th scope="col">Failed</th>
          <th scope="col">Errored</th>
        {/if}
        <th scope="col" title="Mean per scored run with a known price, weighted equally by task">
          Mean scored cost
        </th>
        <th scope="col" title="Priced, scored runs with a complete timeline, weighted equally by task">
          Mean scored turns
        </th>
        {#if !comparison}<th scope="col">Total cost</th>{/if}
      </tr>
    </thead>
    <tbody class="text-text">
      {#each rows as { score, change, runs, ungraded, cost, turns } (score.suite)}
        <tr class="h-8 border-t border-line/60">
          <th scope="row" class="max-w-40 truncate text-left font-semibold text-ink" title={score.suite}>
            {score.suite}
          </th>
          {#if comparison}
            {#if change}
              <td>{count(change.shared)}</td>
              <td><Value text="{percent(change.before, 1)}%" /></td>
              <td class="font-semibold text-ink"><Value text="{percent(change.after, 1)}%" /></td>
              <td>
                <span
                  class={[
                    "text-sm font-semibold",
                    change.change > 0 ? "text-solved" : change.change < 0 ? "text-failed" : "text-ink",
                  ]}
                >
                  {signed(change.change)}
                </span>
                {#if change.error !== null}<span class="text-dim"> ± {percent(change.error, 1)}</span>{/if} pts
              </td>
              <td><Value text="{count(change.before_runs)} → {count(change.after_runs)}" /></td>
              <td>
                {#if change.cost}<Value
                    text="{money(change.cost.before.value)} → {money(change.cost.after.value)}"
                  />{:else}—{/if}
              </td>
              <td>
                {#if change.turns}<Value
                    text="{change.turns.before.value.toFixed(1)} → {change.turns.after.value.toFixed(1)}"
                  />{:else}—{/if}
              </td>
            {:else}
              <td colspan="7" class="pl-4 text-left text-dim">No paired tasks</td>
            {/if}
          {:else}
            <td>
              {#if score.solved === null}{ungraded ? "Not graded" : "No score"}{:else}
                <strong class="text-sm font-semibold text-ink">
                  <Value text="{percent(score.solved, 1)}%" />
                </strong>
                {#if score.error !== null}<span class="text-dim"> ± {percent(score.error, 1)}</span>{/if}
              {/if}
            </td>
            <td><Value text="{score.scored}/{score.tasks}" /></td>
            <td>{count(runs.length)}</td>
            {#each ["pass", "fail", "error"] as status (status)}
              <td>{count(runs.filter((run) => run.status === status).length)}</td>
            {/each}
            <td>
              {#if cost}<Value text={money(cost.value)} />{:else}—{/if}
            </td>
            <td>
              {#if turns}<Value text={turns.value.toFixed(1)} />{:else}—{/if}
            </td>
            <td title={elapsed(runs)}><Value text={totalCost(runs)} /></td>
          {/if}
        </tr>
      {/each}
    </tbody>
  </table>
</section>
{#if comparison}<ComparisonDetails {comparison} />{/if}
