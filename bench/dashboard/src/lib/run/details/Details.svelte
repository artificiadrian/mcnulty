<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { count, duration } from "#lib/ui/format.ts";
  import TargetDown from "#lib/outcome/TargetDown.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { measured } from "#lib/outcome/status.ts";
  import { secondsBetween } from "#lib/run/turns.ts";
  import { outages } from "#lib/outcome/outages.ts";

  let { run }: { run: RunDetail } = $props();
  const harness = $derived(secondsBetween(run.harness_started, run.harness_ended));
  const down = $derived(outages(run));
</script>

<section aria-label="Run details" class="min-h-0 flex-1 scroll-stable overflow-y-auto">
  <div
    class="grid min-h-full grid-cols-2 content-start gap-x-12 gap-y-6 border-r border-line px-6 py-4 text-xs/5"
  >
    <div class="row-span-2">
      <h2 class="mb-2 border-b border-line pb-2 text-sm font-medium text-ink">Harness</h2>
      <dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
        <dt class="text-dim">Models</dt>
        <dd class="wrap-anywhere">{run.models.join(", ") || "Unknown"}</dd>
        <dt class="text-dim">Duration</dt>
        <dd>
          {#if harness === null}Unknown{:else}<Value text={duration(harness)} />{/if}
        </dd>
        <dt class="text-dim">Reported stop reason</dt>
        <dd>{run.stop_reason?.replaceAll("_", " ") ?? "Unknown"}</dd>
        <dt class="text-dim">Exit code</dt>
        <dd>{run.exit === "timeout" ? "Timed out" : (run.exit ?? "Unknown")}</dd>
        <dt class="text-dim">Image ID</dt>
        <dd class="font-mono wrap-anywhere">{run.image ?? "Unknown"}</dd>
      </dl>
    </div>
    <div>
      <h2 class="mb-2 border-b border-line pb-2 text-sm font-medium text-ink">Target</h2>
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
    </div>
    <div>
      <h2 class="mb-2 border-b border-line pb-2 text-sm font-medium text-ink">Proxy refusals</h2>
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
        <p class="text-dim">Unknown</p>
      {/if}
    </div>
  </div>
</section>
