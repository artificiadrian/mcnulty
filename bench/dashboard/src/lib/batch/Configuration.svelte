<script lang="ts">
  import type { BatchDetail } from "../api/schema";
  import { duration, money } from "../ui/format";
  import Value from "../ui/Value.svelte";
  import Prices from "./Prices.svelte";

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
    {#if settings.revisions.length}
      <h2 class="border-t border-line pt-4 text-sm font-semibold text-ink">Suite commits</h2>
      <dl class="grid grid-cols-[--spacing(40)_minmax(0,1fr)] gap-x-4 gap-y-3">
        {#each settings.revisions as revision, i (i)}
          {@render row(revision.suite, revision.commit)}
        {/each}
      </dl>
    {/if}
    {#each settings.versions as version, i (i)}
      <h2 class="border-t border-line pt-4 text-sm font-semibold text-ink">
        {i ? "Continued with other Bench code" : "Bench code"}
      </h2>
      <dl class="grid grid-cols-[--spacing(40)_minmax(0,1fr)] gap-x-4 gap-y-3">
        {@render row("Commit", version.commit)}
        {#if version.patched}
          {@render row("Local changes", `bench-${version.digest.slice(0, 8)}.patch in the batch's folder`)}
        {/if}
      </dl>
      <Prices prices={version.prices} />
    {:else}
      <h2 class="border-t border-line pt-4 text-sm font-semibold text-ink">Bench code and prices</h2>
      <p class="text-dim">Not recorded. Older batches hold only a checksum of them.</p>
    {/each}
  {/if}
</section>
