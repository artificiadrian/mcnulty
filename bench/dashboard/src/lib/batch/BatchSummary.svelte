<script lang="ts">
  import { count, duration, money, percent, plural, signed } from "../ui/format";
  import type { BatchDetail, Run } from "../api/schema";
  import { statuses } from "../ui/status";
  import { runSegments, submissions, suiteRows, type SuiteRow } from "./tasks";
  import StatusMark from "../ui/StatusMark.svelte";
  import Value from "../ui/Value.svelte";

  let { batch, now }: { batch: BatchDetail; now: number } = $props();

  const rows = $derived(suiteRows(batch));
  const segments = $derived(runSegments(batch.runs));
  const stopped = $derived(segments.some(({ status }) => status === "incomplete" || status === "cancelled"));
  const answers = $derived(submissions(batch.runs));
  const comparison = $derived(batch.comparison);
  const usage = $derived(comparison?.usage);

  function seconds(runs: Run[]) {
    return runs.reduce(
      (sum, run) =>
        sum +
        run.seconds +
        (run.status === "running" && run.started !== null ? Math.max(0, now - run.started) / 1000 : 0),
      0,
    );
  }

  function cost(runs: Run[]) {
    const observed = runs.reduce((sum, run) => sum + (run.usd ?? run.spent), 0);
    return runs.some((run) => run.usd === null) ? money(null, observed) : money(observed);
  }

  function details({ runs, average, baseline }: SuiteRow) {
    const lines = [plural(runs.length, "run"), cost(runs), duration(seconds(runs))];
    if (average) lines.push(`Per run ${money(average.usd)}, ${plural(Math.round(average.turns), "turn")}`);
    if (baseline)
      lines.push(`Baseline ${money(baseline.usd)}, ${plural(Math.round(baseline.turns), "turn")}`);
    return lines.join("\n");
  }

  function changeColor(change: number, error: number | null) {
    if (error === null || Math.abs(change) <= 2 * error) return "text-ink";
    return change > 0 ? "text-solved" : "text-failed";
  }
</script>

<section
  aria-label="Batch summary"
  class="flex border-b border-line pr-6 pl-4 text-xs whitespace-nowrap text-dim xl:pl-3 2xl:pl-2"
>
  {#each rows as row (row.score.suite)}
    {@const { score, change } = row}
    <div
      title={details(row)}
      class="flex w-30 shrink-0 flex-col border-r border-line p-2 xl:w-38 xl:px-3 2xl:w-44 2xl:px-4"
    >
      <div class="flex items-center gap-1 xl:gap-2">
        <strong class="text-sm/4 font-semibold text-ink">{score.suite}</strong>
        <span title="{score.scored} of {score.tasks} tasks scored">{score.scored}/{score.tasks}</span>
      </div>
      <div class="flex h-7 items-baseline gap-1 xl:gap-2">
        {#if score.solved === null}
          <span class="text-sm/7">{row.ungraded ? "Not graded" : "No score"}</span>
        {:else}
          <strong class="text-xl/7 font-semibold text-ink xl:text-2xl/7">
            <Value text="{percent(score.solved, 1)}%" />
          </strong>
          {#if score.error !== null}<span title="Standard error">± {percent(score.error, 1)}</span>{/if}
        {/if}
      </div>
      {#if change}
        <div
          class="flex items-center gap-1"
          title="Batch minus baseline in percentage points. Colored when |Δ| > 2 SE"
        >
          <strong class={["text-sm/4 font-semibold", changeColor(change.change, change.error)]}>
            {signed(change.change)}
          </strong>
          {#if change.error !== null}<span title="Standard error">± {percent(change.error, 1)}</span>{/if}
          pts
        </div>
        <span title="Paired score, baseline to batch">
          <span class="sr-only">Paired score, baseline to batch</span>
          <Value text="{percent(change.before, 1)}% → {percent(change.after, 1)}%" />
        </span>
        <span>{plural(change.shared, "shared task")}</span>
      {:else if comparison?.suites.length && score.scored}
        <span>No shared tasks</span>
      {/if}
    </div>
  {/each}

  <div class="@container min-w-0 flex-1 pl-4 xl:pl-6 2xl:pl-8">
    <div
      class="grid h-full grid-cols-[auto_1fr] content-center items-center gap-x-3 py-2 @lg:grid-cols-[minmax(0,1fr)_auto] @lg:content-stretch @lg:gap-x-4 @lg:py-0 @2xl:gap-x-6"
    >
      <div
        class={[
          "flex items-center justify-between gap-2 @lg:row-start-1 @lg:self-end @lg:pt-2",
          usage ? "@max-lg:row-start-3" : "@max-lg:row-start-1 @max-lg:mb-1",
        ]}
      >
        <strong class="text-sm/4 font-semibold text-ink">{plural(batch.runs.length, "run")}</strong>
        {#if batch.live}
          <span class="flex items-center gap-2 text-accent">
            <span class="size-2 rounded-full bg-accent"></span>Running
          </span>
        {:else}
          <span class="text-text">{stopped ? "Stopped early" : "Completed"}</span>
        {/if}
      </div>
      <svg
        aria-hidden="true"
        class={[
          "col-span-full mb-1 h-1 w-full rounded-xs @lg:col-span-1 @lg:row-start-2 @lg:my-1 @lg:h-2",
          usage ? "@max-lg:row-start-1" : "@max-lg:row-start-2",
        ]}
      >
        {#each segments as { status, start, size } (status)}
          <rect
            x="{(100 * start) / batch.runs.length}%"
            width="{(100 * size) / batch.runs.length}%"
            height="100%"
            class={["fill-current stroke-page", statuses[status].color]}
          />
        {/each}
      </svg>
      <div
        class={[
          "col-span-full flex flex-wrap items-center justify-between gap-1 @lg:col-span-1 @lg:row-start-3 @lg:grid @lg:grid-cols-[auto_auto] @lg:self-start @lg:pb-2 @2xl:flex",
          usage ? "@max-lg:row-start-2 @max-lg:mb-1" : "@max-lg:row-start-3",
        ]}
      >
        {#each segments as { status, size } (status)}
          <span class="flex items-center gap-1">
            <StatusMark {status} quiet />
            <strong class="text-sm/4 font-semibold text-ink @lg:ml-1">{count(size)}</strong>
            {statuses[status].word}
          </span>
        {/each}
        {#if answers}
          <span class="col-span-full flex items-center gap-1 text-text">
            {#if answers.assessed}
              Submitted <Value text="{count(answers.correct)}/{count(answers.assessed)}" /> solved flag runs
              {#if answers.unknown}<span>· {count(answers.unknown)} unknown</span>{/if}
            {:else}
              Submission unknown · {plural(answers.unknown, "solved flag run")}
            {/if}
          </span>
        {/if}
      </div>

      <div
        class="contents @lg:col-start-2 @lg:row-span-3 @lg:row-start-1 @lg:flex @lg:flex-col @lg:justify-center @lg:gap-2 @lg:self-stretch @lg:border-l @lg:border-line @lg:py-2 @lg:pl-4 @2xl:pl-6"
      >
        <div
          class={[
            "grid",
            usage
              ? "@max-lg:row-start-4"
              : "@max-lg:col-start-2 @max-lg:row-start-1 @max-lg:mb-1 @max-lg:flex @max-lg:justify-end @max-lg:gap-3",
            comparison ? "@lg:flex @lg:justify-between @lg:gap-4" : "@lg:min-w-44 @lg:gap-2",
          ]}
        >
          <div class="flex items-center justify-between gap-1">
            <span>Total<span class={[!usage && "@max-lg:hidden"]}>&nbsp;cost</span></span>
            <span class="text-sm/4 font-medium text-ink"><Value text={cost(batch.runs)} /></span>
          </div>
          <div class="flex items-center justify-between gap-1">
            <span class={[!usage && "@max-lg:hidden"]}>Total time</span>
            <span class="text-sm/4 font-medium text-ink">
              <Value text={duration(seconds(batch.runs))} />
            </span>
          </div>
        </div>
        {#if comparison}
          <div
            class={usage
              ? "@max-lg:col-start-2 @max-lg:row-span-2 @max-lg:row-start-3 @max-lg:pl-3"
              : "@max-lg:col-span-full @max-lg:row-start-4 @max-lg:mt-1"}
          >
            {#if usage}
              <table aria-label="Per-run comparison" class="w-full text-right">
                <thead>
                  <tr class="*:font-normal">
                    <th scope="col" class="text-left">{plural(usage.shared, "shared task")}</th>
                    <th scope="col" class="pl-3">Batch</th>
                    <th scope="col" class="pl-3">Baseline</th>
                  </tr>
                </thead>
                <tbody class="text-text">
                  <tr>
                    <th scope="row" class="text-left font-normal">Cost per run</th>
                    <td class="pl-3 font-semibold text-ink"><Value text={money(usage.after.usd)} /></td>
                    <td class="pl-3"><Value text={money(usage.before.usd)} /></td>
                  </tr>
                  <tr>
                    <th scope="row" class="text-left font-normal">Turns per run</th>
                    <td class="pl-3 font-semibold text-ink">{count(Math.round(usage.after.turns))}</td>
                    <td class="pl-3">{count(Math.round(usage.before.turns))}</td>
                  </tr>
                </tbody>
              </table>
            {:else}
              <span class="whitespace-normal">
                {comparison.suites.length ? "No shared usage data" : "No tasks scored in both batches"}
              </span>
            {/if}
          </div>
        {/if}
      </div>
    </div>
  </div>
</section>

{#if comparison}
  <details class="border-b border-line px-6 py-1 text-xs/5 text-dim">
    <summary class="cursor-pointer text-text">
      Comparison details · Baseline → Batch
      {#if comparison.conditions.length}
        · {plural(comparison.conditions.length, "condition")} to check{/if}
    </summary>
    <table aria-label="Score exclusions and usage samples" class="w-full text-right">
      <thead>
        <tr class="*:font-normal">
          <th scope="col" class="text-left">Suite</th>
          <th scope="col">Baseline only</th>
          <th scope="col">Batch only</th>
          <th scope="col">Shared, baseline unscored</th>
          <th scope="col">Shared, batch unscored</th>
          <th scope="col">Usage tasks</th>
          <th scope="col">Usage runs / scored</th>
        </tr>
      </thead>
      <tbody class="text-text">
        {#each comparison.exclusions as row (row.suite)}
          {@const pair = comparison.suites.find((item) => item.suite === row.suite)}
          <tr>
            <th scope="row" class="text-left">{row.suite}</th>
            <td>{count(row.baseline_only)}</td>
            <td>{count(row.batch_only)}</td>
            <td>{count(row.baseline_unscored)}</td>
            <td>{count(row.batch_unscored)}</td>
            <td>{count(pair?.usage?.shared ?? 0)}</td>
            <td>
              {#if pair}
                {count(pair.usage?.before.runs ?? 0)}/{count(pair.before_runs)} →
                {count(pair.usage?.after.runs ?? 0)}/{count(pair.after_runs)}
              {:else}
                —
              {/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
    {#each comparison.conditions as line (line)}
      <div class="wrap-anywhere">{line}</div>
    {/each}
  </details>
{/if}
