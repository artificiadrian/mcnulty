<script lang="ts">
  import { goto } from "$app/navigation";
  import { page } from "$app/state";
  import { batchTags } from "#lib/batches/batches.ts";
  import BatchSelect from "#lib/batches/BatchSelect.svelte";
  import { batchPath, here } from "./here.svelte";

  /** The open batch, which also switches to another one. */
  let { batch }: { batch: string } = $props();

  const batches = $derived(page.data.batches);
  const compare = $derived(here.view.section === "compare");
  const against = $derived(here.view.against);
  const base = $derived(compare ? batches.find((other) => other.name === against) : undefined);

  function choose(name: string | null) {
    if (name) void goto(batchPath(name, { against: name === against ? null : against, issue: null }));
  }
</script>

<BatchSelect
  {batches}
  value={batch}
  label="Batch"
  tags={batchTags(batch, against)}
  other={base?.settings?.args}
  onchange={choose}
/>
