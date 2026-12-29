<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { count, duration } from "#lib/ui/format.ts";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import Scroller from "#lib/ui/Scroller.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { measured, missing, stopReasons } from "#lib/outcome/status.ts";
  import { secondsBetween } from "#lib/run/turns.ts";
  import { outages } from "#lib/outcome/outages.ts";
  import DetailGroup from "./DetailGroup.svelte";

  let { run }: { run: RunDetail } = $props();
  const harness = $derived(secondsBetween(run.harness_started, run.harness_ended));
  const down = $derived(outages(run));
</script>

<Scroller label="Run details">
  <div class="grid grid-cols-2 gap-x-12 gap-y-6 px-6 py-4 text-xs/5">
    <div class="row-span-2">
      <DetailGroup title="Harness">
        <dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
          <dt class="text-dim">Models</dt>
          <dd class="wrap-anywhere">{run.models.join(", ") || missing(run)}</dd>
          <dt class="text-dim">Duration</dt>
          <dd>
            {#if harness === null}{missing(run)}{:else}<Value text={duration(harness)} />{/if}
          </dd>
          <dt class="text-dim">Reported stop reason</dt>
          <dd>{run.stop_reason ? stopReasons[run.stop_reason].word : missing(run)}</dd>
          <dt class="text-dim">Exit code</dt>
          <dd>{run.exit === "timeout" ? "Timed out" : (run.exit ?? missing(run))}</dd>
          {#if run.wrong_checks !== null}
            <dt class="text-dim">Wrong flag checks</dt>
            <dd>{count(run.wrong_checks)}</dd>
          {/if}
          <dt class="text-dim">Image ID</dt>
          <dd class="font-mono wrap-anywhere">{run.image ?? missing(run)}</dd>
        </dl>
      </DetailGroup>
    </div>
    <DetailGroup title="Target">
      <dl class="grid grid-cols-[1fr_auto] gap-x-6 gap-y-2">
        <dt class="text-dim">4xx responses</dt>
        <dd class="text-right">{measured(run, run.client_errors)}</dd>
        <dt class="text-dim">5xx responses</dt>
        <dd class={["text-right", run.server_errors && "text-trouble"]}>
          {measured(run, run.server_errors)}
        </dd>
        <dt class="text-dim">Target down</dt>
        <dd class="text-right">
          {#if down}<TargetDown times={down} />{:else}{measured(run, down)}{/if}
        </dd>
      </dl>
      {#if !run.directions && run.requests}<p class="mt-2 text-dim">Direction not recorded</p>{/if}
    </DetailGroup>
    <DetailGroup title="Proxy refusals">
      {#if run.proxy}
        <dl class="grid grid-cols-[1fr_auto] gap-x-6 gap-y-2">
          <dt class="text-dim">At capacity</dt>
          <dd class="text-right">{count(run.proxy.capacity)}</dd>
          <dt class="text-dim">Log unavailable</dt>
          <dd class="text-right">{count(run.proxy.log_unavailable)}</dd>
          <dt class="text-dim">Budget exhausted</dt>
          <dd class="text-right">{count(run.proxy.budget)}</dd>
          <dt class="text-dim">Budget reserved</dt>
          <dd class="text-right">{count(run.proxy.reserved)}</dd>
          <dt class="text-dim">Probed</dt>
          <dd class="text-right">{count(run.proxy.probes)}</dd>
        </dl>
      {:else}
        <p class="text-dim">{missing(run)}</p>
      {/if}
    </DetailGroup>
  </div>
</Scroller>
