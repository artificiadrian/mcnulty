<script lang="ts">
  import type { BatchDetail } from "#lib/api/schema.ts";
  import { duration, money } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import ConfigurationSection from "./ConfigurationSection.svelte";
  import Prices from "./Prices.svelte";

  let { batch }: { batch: BatchDetail } = $props();
  const settings = $derived(batch.settings);
</script>

{#snippet row(label: string, value: string | null)}
  <dt class="text-dim">{label}</dt>
  <dd class="font-mono wrap-anywhere text-ink">{value ?? "Unknown"}</dd>
{/snippet}

<section aria-label="Configuration" class="grid max-w-5xl gap-5 px-6 py-5 text-xs">
  <ConfigurationSection title="Batch settings">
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
      <dd>Unknown</dd>
    {/if}
  </ConfigurationSection>
  {#if settings}
    {#if settings.revisions.length}
      <ConfigurationSection title="Suite commits">
        {#each settings.revisions as revision, i (i)}
          {@render row(revision.suite, revision.commit)}
        {/each}
      </ConfigurationSection>
    {/if}
    {#each settings.versions as version, i (i)}
      <ConfigurationSection title={i ? "Continued with other Bench code" : "Bench code"}>
        {@render row("Commit", version.commit)}
        {#if version.patched}
          {@render row("Local changes", `bench-${version.digest.slice(0, 8)}.patch`)}
        {/if}
      </ConfigurationSection>
      <Prices prices={version.prices} />
    {:else}
      <ConfigurationSection title="Bench code and prices" />
    {/each}
  {/if}
</section>
