<script lang="ts">
  import { goto } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { page } from "$app/state";
  import { here, search, setView } from "./here.svelte";
  import BatchFacts from "./BatchFacts.svelte";
  import BatchSelect from "./BatchSelect.svelte";

  /** Keep both picks visible while the batch scrolls. */
  let { batch }: { batch: string } = $props();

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

<BatchSelect {batches} value={batch} label="Batch" {tags} other={base?.settings?.args} onchange={choose} />
{#if compare}
  {#if against}<span class="text-xs text-dim">vs</span>{/if}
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
{/if}
{#if own}<BatchFacts batch={own} />{/if}
