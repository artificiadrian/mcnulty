<script lang="ts">
  import { page } from "$app/state";
  import { batchTags } from "#lib/batches/batches.ts";
  import BatchSelect from "#lib/batches/BatchSelect.svelte";
  import { here, setView } from "#lib/navigation/here.svelte.ts";

  /** Chooses the batch that this one is compared with. */
  let { batch }: { batch: string } = $props();

  const batches = $derived(page.data.batches);
  const against = $derived(here.view.against);
  const own = $derived(batches.find((other) => other.name === batch));
</script>

{#if against}<span class="shrink-0 text-xs text-dim">Baseline</span>{/if}
<BatchSelect
  {batches}
  value={against}
  label="Baseline"
  none="No baseline"
  tags={batchTags(batch, against)}
  unavailable={batch}
  other={own?.settings?.args}
  onchange={(name: string | null) => void setView({ against: name, section: name ? "compare" : "results" })}
/>
