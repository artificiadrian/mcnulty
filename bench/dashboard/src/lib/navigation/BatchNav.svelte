<script lang="ts">
  import { goto } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { page } from "$app/state";
  import { here, search, setView } from "./here.svelte";
  import BatchSelect from "./BatchSelect.svelte";

  let { batch, baseline = false }: { batch: string; baseline?: boolean } = $props();

  const batches = $derived(page.data.batches);
  const compare = $derived(here.view.section === "compare");
  const against = $derived(here.view.against);
  const own = $derived(batches.find((other) => other.name === batch));
  const base = $derived(compare ? batches.find((other) => other.name === against) : undefined);
  const tags = $derived<Record<string, string>>(
    against ? { [batch]: "Batch", [against]: "Baseline" } : { [batch]: "Batch" },
  );

  function choose(name: string | null) {
    if (name)
      void goto(
        resolve(`/[batch]${search({ against: name === against ? null : against, issue: null })}`, {
          batch: name,
        }),
      );
  }
</script>

{#if baseline}
  {#if against}<span class="shrink-0 text-xs text-dim">Baseline</span>{/if}
  <BatchSelect
    {batches}
    value={against}
    label="Baseline"
    none="No baseline"
    {tags}
    unavailable={batch}
    other={own?.settings?.args}
    onchange={(name: string | null) => void setView({ against: name, section: name ? "compare" : "results" })}
  />
{:else}
  <BatchSelect {batches} value={batch} label="Batch" {tags} other={base?.settings?.args} onchange={choose} />
{/if}
