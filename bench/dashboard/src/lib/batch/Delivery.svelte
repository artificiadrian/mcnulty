<script lang="ts">
  import type { Comparison, Outcomes } from "../api/schema";
  import { count, money } from "../ui/format";
  import Value from "../ui/Value.svelte";

  let { rows, flags }: { rows: Comparison["delivery"]; flags: boolean } = $props();

  function charge({ spending }: Outcomes) {
    return money(spending.unknown ? null : spending.usd, spending.usd);
  }

  function solved(row: Outcomes) {
    return `${count(row.solved)}/${count(row.spending.runs)}`;
  }

  function submitted({ limits }: Outcomes) {
    if (!limits?.submitted) return "—";
    const { correct, assessed } = limits.submitted;
    if (!limits.solved) return "0";
    return assessed ? `${count(correct)}/${count(assessed)}` : "Unknown";
  }

  function pair(before: number | null | undefined, after: number | null | undefined) {
    if (before == null && after == null) return "—";
    return `${before == null ? "—" : count(before)} → ${after == null ? "—" : count(after)}`;
  }

  const unknown = $derived(
    rows.some(({ before, after }) => before.spending.unknown || after.spending.unknown),
  );
</script>

<div class="border-b border-line bg-panel px-6 py-2 text-xs/6 text-dim">
  <table class="w-full text-right" aria-label="Delivery on shared tasks, baseline to batch">
    <thead>
      <tr class="*:font-normal">
        <th scope="col" class="text-left">Baseline → Batch</th>
        <th scope="col">Shared tasks</th>
        <th scope="col">Scored runs</th>
        <th scope="col">Solved / runs</th>
        <th scope="col" title="Solved with exit 0, no timeout and known charge within budget">
          Solved within limits
        </th>
        {#if flags}
          <th scope="col" title="Correct / assessed among solves within limits"> Also submitted </th>
        {/if}
        <th scope="col" title="All runs on shared tasks, including excluded runs">Shared cost</th>
        {#if unknown}<th scope="col" title="Runs without a final charge">Unpriced runs</th>{/if}
      </tr>
    </thead>
    <tbody class="text-text">
      {#each rows as { suite, shared, planned, before, after } (suite)}
        <tr>
          <th scope="row" class="text-left font-medium text-ink">
            {suite}
            <span class="ml-1 font-normal text-dim">{planned ? "Planned" : "Plan unknown"}</span>
          </th>
          <td>{count(shared)}</td>
          <td><Value text={pair(before.scored, after.scored)} /></td>
          <td class="font-semibold text-ink"><Value text="{solved(before)} → {solved(after)}" /></td>
          <td><Value text={pair(before.limits?.solved, after.limits?.solved)} /></td>
          {#if flags}
            <td><Value text="{submitted(before)} → {submitted(after)}" /></td>
          {/if}
          <td class="font-semibold text-ink"><Value text="{charge(before)} → {charge(after)}" /></td>
          {#if unknown}<td>
              <Value text={pair(before.spending.unknown, after.spending.unknown)} />
            </td>{/if}
        </tr>
      {/each}
    </tbody>
  </table>
</div>
