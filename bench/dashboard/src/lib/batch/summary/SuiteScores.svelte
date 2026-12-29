<script lang="ts">
  import Score from "#lib/batches/Score.svelte";
  import { totalCost } from "#lib/outcome/cost.ts";
  import { count, money } from "#lib/ui/format.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { runTime, type SuiteRow } from "./summary";

  /** How the batch did in each suite. */
  let { rows, now, live }: { rows: SuiteRow[]; now: number; live: boolean } = $props();
</script>

<table class="my-2 w-full text-right whitespace-nowrap" aria-label="Suite scores">
  <thead>
    <tr class="h-6 *:font-normal">
      <th scope="col" class="text-left">Suite</th>
      <th scope="col" title="Mean pass rate and standard error over scored tasks">Score ± SE</th>
      <th scope="col">Scored tasks</th>
      <th scope="col">Runs</th>
      <th scope="col">Solved</th>
      <th scope="col">Failed</th>
      <th scope="col">Errored</th>
      <th scope="col" title="Mean per scored run with a known price, weighted equally by task">
        Mean scored cost
      </th>
      <th scope="col" title="Priced, scored runs with a complete timeline, weighted equally by task">
        Mean scored turns
      </th>
      <th scope="col">Total cost</th>
    </tr>
  </thead>
  <tbody class="text-text">
    {#each rows as { score, runs, unread, cost, turns } (score.suite)}
      <tr class="h-8 border-t border-line/60">
        <th scope="row" class="max-w-40 truncate text-left font-semibold text-ink" title={score.suite}>
          {score.suite}
        </th>
        <td>
          <Score solved={score.solved} error={score.error} headline />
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
          {#if turns}<Value text={turns.value.toFixed(1)} />{:else if unread}<Unread />{:else}—{/if}
        </td>
        <td title={runTime(runs, now, live)}><Value text={totalCost(runs)} /></td>
      </tr>
    {/each}
  </tbody>
</table>
