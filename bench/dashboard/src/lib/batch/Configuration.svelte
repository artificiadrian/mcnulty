<script lang="ts">
  import type { BatchDetail } from "../api/schema";
  import { duration, money } from "../ui/format";
  import Value from "../ui/Value.svelte";

  let { batch }: { batch: BatchDetail } = $props();
  const settings = $derived(batch.settings);
</script>

{#snippet row(label: string, value: string | null | undefined)}
  <dt class="text-dim">{label}</dt>
  <dd class="font-mono wrap-anywhere text-ink">{value ?? "Unknown"}</dd>
{/snippet}

<section aria-label="Configuration" class="grid max-w-5xl gap-5 px-6 py-5 text-xs">
  <h2 class="text-sm font-semibold text-ink">Batch settings</h2>
  <dl class="grid grid-cols-[--spacing(40)_minmax(0,1fr)] gap-x-4 gap-y-3">
    {@render row("Batch ID", batch.name)}
    {#if settings}
      {@render row("Image", settings.image)}
      {@render row("Runtime", settings.runtime === "" ? "Docker default" : settings.runtime)}
      <dt class="text-dim">Arguments</dt>
      <dd class="flex flex-wrap gap-2 font-mono wrap-anywhere">
        {#each settings.args as arg, i (i)}<code class="rounded-sm bg-raised px-1">
            {arg}
          </code>{:else}None{/each}
      </dd>
      <dt class="text-dim">Limits per run</dt>
      <dd class="flex gap-4">
        <Value text={money(settings.cents / 100)} /><Value text={duration(settings.timeout)} />
      </dd>
      <dt class="text-dim">Repeats</dt>
      <dd>{settings.repeat}</dd>
    {:else}
      <dt class="text-dim">Settings</dt>
      <dd>Unavailable</dd>
    {/if}
  </dl>
  {#if settings}
    <h2 class="border-t border-line pt-4 text-sm font-semibold text-ink">Source revisions</h2>
    <dl class="grid grid-cols-[--spacing(40)_minmax(0,1fr)] gap-x-4 gap-y-3">
      {@render row("Runner", settings.runner_revision)}
      {@render row("Pricing catalog", settings.pricing_revision)}
      {#each settings.revisions as revision, i (i)}
        {@render row(revision.suite, revision.commit)}
      {/each}
    </dl>
  {/if}
</section>
