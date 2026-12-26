<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import { atMost, count, money, percent, plural, signed } from "#lib/ui/format.ts";
  import { statuses } from "#lib/outcome/status.ts";
  import Delivery from "./Delivery.svelte";
  import Value from "#lib/ui/Value.svelte";

  let { comparison }: { comparison: Comparison } = $props();

  const gaps = $derived(comparison.delivery.filter(({ before, after }) => before.gaps || after.gaps));
  const flags = $derived(comparison.delivery.some(({ before, after }) => before.answers || after.answers));

  type Change = Comparison["suites"][number];

  function spend(amount: Comparison["spending"][number]["before"]) {
    if (!amount.runs) return "—";
    return `${amount.lost_usd ? atMost(amount.usd) : money(amount.usd)} known · ${count(amount.unknown)} unknown of ${count(amount.runs)}`;
  }
</script>

{#snippet sample(row: Change, label: string, pair: Change["cost"], format: (value: number) => string)}
  <tr>
    <th scope="row" class="text-left font-normal">{row.suite} · {label}</th>
    <td>{count(pair?.shared ?? 0)}/{count(row.shared)}</td>
    <td>
      {count(pair?.before.runs ?? 0)}/{count(row.before_runs)} → {count(pair?.after.runs ?? 0)}/{count(
        row.after_runs,
      )}
    </td>
    {#if pair}
      <td><Value text={format(pair.before.value)} /> → <Value text={format(pair.after.value)} /></td>
      <td>
        <Value text="{percent(pair.before.solved, 1)}%" /> → <Value text="{percent(pair.after.solved, 1)}%" />
      </td>
    {:else}
      <td>—</td><td>—</td>
    {/if}
  </tr>
{/snippet}

{#if comparison.delivery.length}
  <Delivery rows={comparison.delivery} {flags} />
{/if}

<details class="border-b border-line px-6 py-1 text-xs/5 text-dim">
  <summary class="cursor-pointer text-text">
    Comparison details · Baseline → Batch · ± SE across tasks
    {#if gaps.length}
      · Gaps in {plural(gaps.length, "suite")}
    {/if}
    {#if comparison.conditions.length}
      · {plural(comparison.conditions.length, "condition")} to check{/if}
  </summary>
  {#if comparison.delivery.length}
    <table aria-label="Run outcomes on shared tasks" class="mt-1 mb-2 w-full text-right">
      <thead>
        <tr class="text-text *:font-medium">
          <th scope="col" rowspan="2" class="text-left align-bottom">Shared tasks</th>
          <th scope="colgroup" colspan="3" class="border-b border-line text-center">Excluded runs</th>
          <th scope="colgroup" colspan="3" class="border-b border-l border-line text-center">Run limits</th>
          {#if flags}
            <th scope="colgroup" colspan="4" class="border-b border-l border-line text-center">
              Answers on solved flag runs
            </th>
          {/if}
        </tr>
        <tr class="*:font-normal">
          <th scope="col">Errored</th>
          <th scope="col">Cancelled</th>
          <th scope="col" class="pr-3">Unfinished</th>
          <th scope="col" class="border-l border-line">Timeouts</th>
          <th scope="col">Over budget</th>
          <th scope="col" class="pr-3" title="Solved with unknown exit or cost">Unresolved</th>
          {#if flags}
            <th scope="col" class="border-l border-line">Submitted</th>
            <th scope="col" title="Solved without an answer file">Missing</th>
            <th scope="col" title="Solved with an incorrect answer">Incorrect</th>
            <th scope="col" title="Solved with unknown verdict or missing file check">Unknown</th>
          {/if}
        </tr>
      </thead>
      <tbody class="text-text">
        {#each comparison.delivery as { suite, before, after } (suite)}
          {#each [before, after] as row, index (index)}
            <tr>
              <th scope="row" class="text-left font-normal">{suite} · {index ? "Batch" : "Baseline"}</th>
              <td>{count(row.errors)}</td>
              <td>{count(row.cancelled)}</td>
              <td class="pr-3">{count(row.unfinished)}</td>
              <td class="border-l border-line">{count(row.timeouts)}</td>
              <td>{row.limits?.over ?? "—"}</td>
              <td class="pr-3">{row.limits?.unresolved ?? "—"}</td>
              {#if flags}
                <td class="border-l border-line">{row.answers?.submitted ?? "—"}</td>
                <td>{row.answers?.missing ?? "—"}</td>
                <td>{row.answers?.incorrect ?? "—"}</td>
                <td>{row.answers?.unknown ?? "—"}</td>
              {/if}
            </tr>
          {/each}
        {/each}
      </tbody>
    </table>
  {/if}
  {#if comparison.suites.length}
    <p class="mb-1 text-text">
      All suites · Mean per scored run
      {#if comparison.cost}
        · Cost on {plural(comparison.cost.shared, "paired task")}
        <Value text="{money(comparison.cost.before.value)} → {money(comparison.cost.after.value)}" />
      {:else}· No shared cost data{/if}
      {#if comparison.turns}
        · Turns on {plural(comparison.turns.shared, "paired task")}
        <Value
          text="{comparison.turns.before.value.toFixed(1)} → {comparison.turns.after.value.toFixed(1)}"
        />
      {/if}
    </p>
    <table aria-label="Comparison samples" class="mb-2 w-full border-t border-line text-right">
      <thead>
        <tr class="*:font-normal">
          <th scope="col" class="text-left">Suite · Metric</th>
          <th scope="col">Tasks / paired</th>
          <th scope="col">Runs / scored</th>
          <th scope="col">Per run</th>
          <th scope="col">Solved in sample</th>
        </tr>
      </thead>
      <tbody class="text-text">
        {#each comparison.suites as row (row.suite)}
          {@render sample(row, "Cost", row.cost, money)}
          {@render sample(row, "Turns", row.turns, (value) => value.toFixed(1))}
          {#if row.submissions}
            {@render sample(
              row,
              "Correct answers",
              row.submissions.sample,
              (value) => percent(value, 1) + "%",
            )}
            {#if row.submissions.before_unknown || row.submissions.after_unknown}
              <tr class="text-dim">
                <td colspan="5" class="text-left">
                  Unknown verdicts on shared scored tasks · {count(row.submissions.before_unknown)} → {count(
                    row.submissions.after_unknown,
                  )}
                </td>
              </tr>
            {/if}
          {/if}
        {/each}
      </tbody>
    </table>
  {/if}
  {#each gaps as item (item.suite)}
    <div>
      {item.suite} · Gaps on {plural(
        item.shared,
        item.planned ? "shared planned task" : "shared recorded task",
      )} ·
      <Value
        text="{count(item.before.gaps)}/{count(item.before.spending.runs)} → {count(item.after.gaps)}/{count(
          item.after.spending.runs,
        )}"
      />
      {#if item.bounds}
        · Hypothetical Δ <Value text={signed(item.bounds.low)} /> to <Value text={signed(item.bounds.high)} /> pts
      {/if}
    </div>
  {/each}
  {#each comparison.spending as row (`${row.suite}/${row.status}`)}
    <div>
      {row.suite} · Whole suite · {statuses[row.status].word} · {spend(row.before)} → {spend(row.after)}
    </div>
  {/each}
  {#each comparison.exclusions as row (row.suite)}
    {#if row.baseline_only || row.batch_only || row.baseline_unscored || row.batch_unscored}
      <div>
        {row.suite} · Tasks · {count(row.baseline_only)} baseline only · {count(row.batch_only)} batch only · Shared
        but unscored {count(row.baseline_unscored)} → {count(row.batch_unscored)}
      </div>
    {/if}
  {/each}
  {#if comparison.conditions.length}
    <div class="mt-1 flex flex-wrap gap-x-6 border-t border-line pt-1">
      {#each comparison.conditions as line (line)}
        <span class="wrap-anywhere">{line}</span>
      {/each}
    </div>
  {/if}
</details>
