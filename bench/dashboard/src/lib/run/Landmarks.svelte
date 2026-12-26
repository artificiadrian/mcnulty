<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { setView } from "#lib/navigation/here.svelte.ts";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import { loopLength } from "#lib/outcome/repeats.ts";
  import { refusals } from "#lib/outcome/status.ts";
  import { compactions } from "#lib/run/compactions.ts";
  import { plural } from "#lib/ui/format.ts";
  import TextButton from "#lib/ui/TextButton.svelte";

  /** Links to what stands out in a run: refusals, compactions, errors, the flag or a loop, and the last reply. */
  let { run, onjump }: { run: RunDetail; onjump: (turn: number) => void } = $props();

  const refused = $derived(refusals(run));
  const compacted = $derived(compactions(run.timeline));
  const failure = $derived(run.timeline.findLast((turn) => turn.failure));
  const origin = $derived(run.observation?.turn);
  const loop = $derived(
    run.status !== "running" && loopLength(run.longest_repeat) ? run.longest_repeat : null,
  );
  const reply = $derived(run.timeline.findLast((turn) => turn.answered));
</script>

<div class="flex flex-wrap items-center justify-end gap-x-4 text-xs text-text">
  {#if refused}
    <TextButton onclick={() => void setView({ panel: "details" })}>
      {plural(refused, "proxy refusal")}
    </TextButton>
  {/if}
  {#if compacted[0]}
    {@const first = compacted[0].turn}
    <TextButton onclick={() => onjump(first)}>{plural(compacted.length, "compaction")}</TextButton>
  {/if}
  {#if failure}
    <TextButton tone="failed" onclick={() => onjump(failure.number)}>
      {plural(run.model_errors, "model error")} · Last on turn {failure.number}
    </TextButton>
  {/if}
  {#if origin != null}
    <TextButton onclick={() => onjump(origin)}>
      <span class="flex items-center gap-1"><FlagMark /> Flag first observed · Turn {origin}</span>
    </TextButton>
  {:else if loop}
    <TextButton onclick={() => onjump(loop.first)}>
      Repeated output · Turns {loop.first} to {loop.last}
    </TextButton>
  {/if}
  {#if reply}
    <TextButton onclick={() => onjump(reply.number)}>Last model reply · Turn {reply.number}</TextButton>
  {/if}
</div>
