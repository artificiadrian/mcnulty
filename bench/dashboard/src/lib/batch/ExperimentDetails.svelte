<script lang="ts">
  import type { BatchSummary } from "../api/schema";
  import { count, limits, percent } from "../ui/format";
  import { statuses } from "../ui/status";
  import Value from "../ui/Value.svelte";
  import type { outcomeSegments } from "./tasks";

  let { batch, segments }: { batch: BatchSummary; segments: ReturnType<typeof outcomeSegments> } = $props();
  const settings = $derived(batch.settings);
</script>

<div class="grid grid-cols-2 items-start gap-12 bg-panel py-3 pr-6 pl-14 text-xs">
  <table class="w-full text-right" aria-label="Suite scores">
    <thead class="text-dim">
      <tr class="h-6 *:font-normal">
        <th scope="col" class="text-left">Suite</th>
        <th scope="col">Scored tasks</th>
        <th scope="col">Score ± SE</th>
      </tr>
    </thead>
    <tbody>
      {#each batch.scores as score (score.suite)}
        <tr class="h-7 border-t border-line">
          <th scope="row" class="text-left font-medium wrap-anywhere text-ink">{score.suite}</th>
          <td class="whitespace-nowrap">{count(score.scored)}/{count(score.tasks)}</td>
          <td class="whitespace-nowrap text-ink">
            {#if score.solved === null}No score{:else}
              <Value text={percent(score.solved, 1) + "%"} />
              {#if score.error !== null}<span class="text-dim"> ± {percent(score.error, 1)}</span>{/if}
            {/if}
          </td>
        </tr>
      {:else}
        <tr><td class="text-left text-dim" colspan="3">No suites</td></tr>
      {/each}
    </tbody>
  </table>
  <div class="grid gap-2 py-1">
    <div class="flex flex-wrap gap-x-4 gap-y-1">
      {#each segments as { status, size } (status)}
        <span><span class={statuses[status].color}>{count(size)}</span> {statuses[status].word}</span>
      {/each}
    </div>
    {#if settings}
      <div class="flex gap-4 text-dim">
        <span>Repeats <span class="text-text">{settings.repeat}</span></span>
        <span>Limits per run <span class="text-text"><Value text={limits(settings)} /></span></span>
      </div>
      <div class="font-mono wrap-anywhere">{settings.image} {settings.args.join(" ")}</div>
    {:else}Unknown settings{/if}
  </div>
</div>
