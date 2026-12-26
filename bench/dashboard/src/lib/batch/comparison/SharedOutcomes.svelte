<script lang="ts">
  import type { Comparison } from "#lib/api/schema.ts";
  import { count } from "#lib/ui/format.ts";

  /** How the runs on shared tasks ended, before and after. `flags` adds the answers of solved flag runs. */
  let { rows, flags }: { rows: Comparison["delivery"]; flags: boolean } = $props();
</script>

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
    {#each rows as { suite, before, after } (suite)}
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
