<script lang="ts">
  import type { Comparison, Outcomes } from "../api/schema";
  import { count, money } from "../ui/format";
  import Value from "../ui/Value.svelte";

  let { rows }: { rows: Comparison["delivery"] } = $props();

  function charge({ spending }: Outcomes) {
    return money(spending.unknown ? null : spending.usd, spending.usd);
  }

  function solved(row: Outcomes) {
    return `${count(row.solved)}/${count(row.spending.runs)}`;
  }

  const flags = $derived(rows.some(({ before, after }) => before.answers || after.answers));
  const unknown = $derived(
    rows.some(({ before, after }) => before.spending.unknown || after.spending.unknown),
  );
</script>

<div class="border-b border-line px-6 py-1 text-xs/5 text-dim">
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
          <th scope="col" title="Solved within limits with a correct flag in the saved answer">
            Also submitted
          </th>
        {/if}
        <th scope="col" title="All runs on shared tasks, including excluded runs">Total cost</th>
        {#if unknown}<th scope="col">Unknown cost</th>{/if}
      </tr>
    </thead>
    <tbody class="text-text">
      {#each rows as { suite, shared, planned, before, after } (suite)}
        <tr>
          <th scope="row" class="text-left font-medium text-ink">
            {suite}
            <span class="ml-1 font-normal text-dim">{planned ? "Planned" : "Recorded · plan unknown"}</span>
          </th>
          <td>{count(shared)}</td>
          <td><Value text="{count(before.scored)} → {count(after.scored)}" /></td>
          <td class="font-semibold text-ink"><Value text="{solved(before)} → {solved(after)}" /></td>
          <td><Value text="{before.limits?.solved ?? '—'} → {after.limits?.solved ?? '—'}" /></td>
          {#if flags}
            <td><Value text="{before.limits?.submitted ?? '—'} → {after.limits?.submitted ?? '—'}" /></td>
          {/if}
          <td class="font-semibold text-ink"><Value text="{charge(before)} → {charge(after)}" /></td>
          {#if unknown}<td>
              <Value text="{count(before.spending.unknown)} → {count(after.spending.unknown)}" />
            </td>{/if}
        </tr>
      {/each}
    </tbody>
  </table>
</div>
