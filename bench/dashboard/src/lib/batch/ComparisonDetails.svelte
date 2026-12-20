<script lang="ts">
  import type { Comparison } from "../api/schema";
  import { count, money, percent, plural, signed } from "../ui/format";
  import { statuses } from "../ui/status";
  import Delivery from "./Delivery.svelte";
  import Value from "../ui/Value.svelte";

  let { comparison }: { comparison: Comparison } = $props();

  const gaps = $derived(comparison.delivery.filter(({ before, after }) => before.gaps || after.gaps));
  const flags = $derived(comparison.delivery.some(({ before, after }) => before.answers || after.answers));

  type Change = Comparison["suites"][number];

  function spend(amount: Comparison["spending"][number]["before"]) {
    if (!amount.runs) return "—";
    return `${money(amount.usd)} known · ${count(amount.unknown)} unknown of ${count(amount.runs)}`;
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
  <Delivery rows={comparison.delivery} />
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
    <table aria-label="Run outcomes on shared tasks" class="my-1 w-full text-right">
      <thead>
        <tr class="*:font-normal">
          <th scope="col" class="text-left">Shared tasks</th>
          <th scope="col">Errored</th>
          <th scope="col">Cancelled</th>
          <th scope="col">Unfinished</th>
          <th scope="col">Timeouts</th>
          <th scope="col">Over budget</th>
          <th scope="col" title="Solved, but exit or cost unknown">Limits unknown</th>
          {#if flags}
            <th scope="col" title="Of solved flag runs">Submitted</th>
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
              <td>{count(row.unfinished)}</td>
              <td>{count(row.timeouts)}</td>
              <td>{row.limits?.over ?? "—"}</td>
              <td>{row.limits?.unresolved ?? "—"}</td>
              {#if flags}
                <td>{row.answers?.submitted ?? "—"}</td>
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
    <table aria-label="Comparison samples" class="w-full text-right">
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
  {#each comparison.conditions as line (line)}
    <div class="wrap-anywhere">{line}</div>
  {/each}
</details>
