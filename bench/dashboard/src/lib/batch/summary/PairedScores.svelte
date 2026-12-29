<script lang="ts">
  import { count, money, percent, signed } from "#lib/ui/format.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import Value from "#lib/ui/Value.svelte";
  import type { SuiteRow } from "./summary";

  /** Each suite against the baseline, over the tasks that both have scored. */
  let { rows, unread }: { rows: SuiteRow[]; /** Whether timelines are still read. */ unread: boolean } =
    $props();
</script>

<table class="my-2 w-full text-right whitespace-nowrap" aria-label="Paired scores">
  <thead>
    <tr class="h-6 *:font-normal">
      <th scope="col" class="text-left">Suite</th>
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
      <th scope="col" title="Mean per scored run with a known price, weighted equally by task">
        Mean scored cost
      </th>
      <th scope="col" title="Priced, scored runs with a complete timeline, weighted equally by task">
        Mean scored turns
      </th>
    </tr>
  </thead>
  <tbody class="text-text">
    {#each rows as { score, change } (score.suite)}
      <tr class="h-8 border-t border-line/60">
        <th scope="row" class="max-w-40 truncate text-left font-semibold text-ink" title={score.suite}>
          {score.suite}
        </th>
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
              />{:else if unread}<Unread />{:else}—{/if}
          </td>
        {:else}
          <td colspan="7" class="pl-4 text-left text-dim">No paired tasks</td>
        {/if}
      </tr>
    {/each}
  </tbody>
</table>
