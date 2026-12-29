<script lang="ts">
  import type { BatchRun } from "#lib/api/schema.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import Notice from "#lib/ui/Notice.svelte";
  import ErrorCauses from "./ErrorCauses.svelte";
  import { errorGroups } from "./errors";
  import ErrorTable from "./ErrorTable.svelte";

  let { batch, errors }: { batch: string; errors: BatchRun[] } = $props();
  const issue = $derived(here.view.issue);
  const groups = $derived(errorGroups(errors, issue));
  const selected = $derived(groups.find((group) => group.id === issue));
  const rows = $derived(issue ? (selected?.attempts ?? []) : errors);
</script>

{#if !errors.length}
  <Notice title="No errored runs" />
{:else}
  <div class="grid grid-cols-[minmax(0,1fr)_minmax(0,3fr)] items-start">
    <ErrorCauses {batch} errors={errors.length} {groups} {selected} />
    <section aria-label="Errored attempts" class="min-w-0">
      {#if !rows.length}
        <Notice title="Error group unavailable">
          <button type="button" onclick={() => void setView({ issue: null })}>Show all errors</button>
        </Notice>
      {:else}
        <ErrorTable {batch} runs={rows} cause={selected?.label} />
      {/if}
    </section>
  </div>
{/if}
