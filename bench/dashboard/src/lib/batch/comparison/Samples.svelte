<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import { count, money, percent } from "#lib/ui/format.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import Value from "#lib/ui/Value.svelte";

  type Change = Comparison["suites"][number];

  /** How many tasks and runs stand behind each compared mean. */
  let { suites, unread }: { suites: Change[]; /** Whether timelines are still read. */ unread: boolean } =
    $props();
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
    {#each suites as row (row.suite)}
      {@render sample(row, "Cost", row.cost, money)}
      {#if unread}
        <tr>
          <th scope="row" class="text-left font-normal">{row.suite} · Turns</th>
          <td colspan="4"><Unread /></td>
        </tr>
      {:else}
        {@render sample(row, "Turns", row.turns, (value) => value.toFixed(1))}
      {/if}
      {#if row.submissions}
        {@render sample(row, "Correct answers", row.submissions.sample, (value) => percent(value, 1) + "%")}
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
