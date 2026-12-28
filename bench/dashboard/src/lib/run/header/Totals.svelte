<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { runCost } from "#lib/outcome/cost.ts";
  import { measured } from "#lib/outcome/status.ts";
  import { compact, count, elapsed } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import Fact from "./Fact.svelte";

  /** What the run took: time, cost, turns, tokens, requests and callbacks. */
  let { run, total, unfinished }: { run: RunDetail; total: number; unfinished: boolean } = $props();
</script>

<dl class="flex max-w-1/2 flex-wrap items-center gap-x-4 gap-y-2 py-3 xl:gap-x-6">
  <Fact label="Total time"><Value text={elapsed(total, unfinished)} /></Fact>
  <Fact label="Cost"><Value text={runCost(run)} /></Fact>
  <Fact label="Turns">{measured(run, run.turns)}</Fact>
  <Fact label="Tokens in" title={measured(run, run.input_tokens)}>
    <Value text={measured(run, run.input_tokens, compact)} />
  </Fact>
  <Fact label="Tokens out" title={measured(run, run.output_tokens)}>
    <Value text={measured(run, run.output_tokens, compact)} />
  </Fact>
  <Fact label="Requests">{measured(run, run.requests)}</Fact>
  {#if run.callbacks}<Fact label="Callbacks">{count(run.callbacks)}</Fact>{/if}
</dl>
