<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { secondsBetween } from "#lib/run/turns.ts";
  import { duration, money } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  /** Where the grader found the flag, and when and at what cost the agent first saw it. */
  let { run }: { run: RunDetail } = $props();

  const sources = { answer: "report.md", proxy: "proxy log", output: "other output" };
  const seen = $derived(run.observation);
  const discovered = $derived(secondsBetween(run.harness_started, seen?.time ?? null));
</script>

<div class="flex flex-wrap gap-x-6 px-6 py-3 text-xs/5 text-dim">
  {#if run.match_source}
    <span title="First match in grading order">
      Grader match · <span class="text-ink">{sources[run.match_source]}</span>
    </span>
  {/if}
  {#if seen}
    <span>
      Flag first observed{seen.source ? ` in ${seen.source}` : ""}
      {#if discovered !== null}<Value text={duration(discovered)} /> after harness start{:else}· Time unknown{/if}
      {#if run.harness_ended !== null && seen.time > run.harness_ended}
        (after exit){/if}
      · <Value text={money(seen.uncertain ? null : seen.spent, seen.spent ?? 0)} />
    </span>
  {/if}
</div>
