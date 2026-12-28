<script lang="ts">
  import type { Turn } from "#lib/api/schema.ts";
  import { type Compacted, contextChange } from "#lib/run/compactions.ts";
  import type { Outage } from "#lib/outcome/outages.ts";
  import { countRequests, seconds, serverErrors, type turnSpans } from "#lib/run/turns.ts";
  import { clock, count, duration } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** The facts about the turn under the pointer. */
  let {
    turn,
    compacted,
    spans,
    since,
    outages,
  }: {
    turn: Turn;
    /** Set when the turn shortened the context. */
    compacted: Compacted | undefined;
    spans: ReturnType<typeof turnSpans>;
    /** When the chart begins, from which the turn's start counts. */
    since: number;
    /** The outages that began in this turn. */
    outages: Outage[];
  } = $props();

  const errors = $derived(serverErrors(turn));
  const requests = $derived(countRequests(turn.statuses));
  const context = $derived(contextChange(compacted ?? { before: turn.input_tokens, after: null }));
</script>

<p class="font-medium text-ink">Turn {turn.number}{compacted ? ", compacted" : ""}</p>
<dl class="grid grid-cols-[auto_auto] gap-x-4">
  <dt class="text-dim">Start</dt>
  <dd class="text-right"><Value text={clock(turn.asked - since)} /></dd>
  {#if context}
    <dt class="text-dim">Context</dt>
    <dd class="text-right"><Value text={context} /></dd>
  {/if}
  {#if compacted}
    <dt class="text-dim">Calls kept</dt>
    <dd class="text-right">{count(compacted.kept)}</dd>
  {/if}
  <dt class="text-dim">Model</dt>
  <dd class="text-right"><Value text={duration(seconds(spans.model))} /></dd>
  {#if !compacted}
    <dt class="text-dim">Code</dt>
    <dd class="text-right"><Value text={duration(seconds(spans.code))} /></dd>
  {/if}
  <!-- Code from an earlier turn can still send requests while the model writes its notes. -->
  {#if !compacted || requests}
    <dt class="text-dim">Requests</dt>
    <dd class="text-right">{count(requests)}</dd>
  {/if}
  {#if turn.callbacks}
    <dt class="text-dim">Callbacks</dt>
    <dd class="text-right">{count(turn.callbacks)}</dd>
  {/if}
</dl>
{#if errors}<p class="text-trouble">5xx {count(errors)}</p>{/if}
{#each outages as outage, index (index)}
  <p class="text-down">{outage.service} {outage.texts.join(", ")}</p>
{/each}
