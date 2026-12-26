<script lang="ts">
  import type { Turn } from "#lib/api/schema.ts";
  import type { Outage } from "#lib/outcome/outages.ts";
  import { countRequests, seconds, serverErrors, type turnSpans } from "#lib/run/turns.ts";
  import { clock, count, duration } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** The facts about the turn under the pointer. */
  let {
    turn,
    spans,
    since,
    outages,
  }: {
    turn: Turn;
    spans: ReturnType<typeof turnSpans>;
    /** When the chart begins, from which the turn's start counts. */
    since: number;
    /** The outages that began in this turn. */
    outages: Outage[];
  } = $props();

  const errors = $derived(serverErrors(turn));
</script>

<p class="font-medium text-ink">Turn {turn.number}</p>
<dl class="grid grid-cols-[auto_auto] gap-x-4">
  <dt class="text-dim">Start</dt>
  <dd class="text-right"><Value text={clock(turn.asked - since)} /></dd>
  <dt class="text-dim">Model</dt>
  <dd class="text-right"><Value text={duration(seconds(spans.model))} /></dd>
  <dt class="text-dim">Code</dt>
  <dd class="text-right"><Value text={duration(seconds(spans.code))} /></dd>
  <dt class="text-dim">Requests</dt>
  <dd class="text-right">{count(countRequests(turn.statuses))}</dd>
</dl>
{#if errors}<p class="text-trouble">5xx {count(errors)}</p>{/if}
{#each outages as outage, index (index)}
  <p class="text-down">{outage.service} {outage.texts.join(", ")}</p>
{/each}
