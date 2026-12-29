<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import { atMost, count, money, plural, signed } from "#lib/ui/format.ts";
  import { statuses } from "#lib/outcome/status.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import Value from "#lib/ui/Value.svelte";
  import Delivery from "./Delivery.svelte";
  import Samples from "./Samples.svelte";
  import SharedOutcomes from "./SharedOutcomes.svelte";

  let { comparison }: { comparison: Comparison } = $props();

  const gaps = $derived(comparison.delivery.filter(({ before, after }) => before.gaps || after.gaps));
  const flags = $derived(comparison.delivery.some(({ before, after }) => before.answers || after.answers));

  function spend(amount: Comparison["spending"][number]["before"]) {
    if (!amount.runs) return "—";
    return `${amount.lost_usd ? atMost(amount.usd) : money(amount.usd)} known · ${count(amount.unknown)} unknown of ${count(amount.runs)}`;
  }
</script>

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
    <SharedOutcomes rows={comparison.delivery} {flags} />
  {/if}
  {#if comparison.suites.length}
    <p class="mb-1 text-text">
      All suites · Mean per scored run
      {#if comparison.cost}
        · Cost on {plural(comparison.cost.shared, "paired task")}
        <Value text="{money(comparison.cost.before.value)} → {money(comparison.cost.after.value)}" />
      {:else}· No shared cost data{/if}
      {#if comparison.unread}· Turns <Unread />{/if}
      {#if comparison.turns}
        · Turns on {plural(comparison.turns.shared, "paired task")}
        <Value
          text="{comparison.turns.before.value.toFixed(1)} → {comparison.turns.after.value.toFixed(1)}"
        />
      {/if}
    </p>
    <Samples suites={comparison.suites} unread={comparison.unread > 0} />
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
