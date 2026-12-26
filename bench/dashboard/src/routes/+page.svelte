<script lang="ts">
  import BaselineBar from "#lib/experiments/BaselineBar.svelte";
  import ExperimentTable from "#lib/experiments/ExperimentTable.svelte";
  import LoadingLine from "#lib/navigation/LoadingLine.svelte";
  import Wordmark from "#lib/navigation/Wordmark.svelte";
  import { batchText, sharedStarts } from "#lib/batches/batches.ts";
  import { snapshot } from "$app/navigation";
  import { batchPath } from "#lib/navigation/here.svelte.ts";
  import { matcher } from "#lib/ui/search.ts";
  import { count } from "#lib/ui/format.ts";
  import Notice from "#lib/ui/Notice.svelte";
  import SearchField from "#lib/ui/SearchField.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  let toolbarHeight = $state(0);
  let query = $state("");
  let against = $state<string | null>(null);
  let expanded = $state<string | null>(null);
  snapshot({
    capture: () => ({ query, against, expanded }),
    restore: (state) => ({ query, against, expanded } = state),
  });

  const batches = $derived(data.batches);
  const newest = $derived(batches[0]);
  const baseline = $derived(batches.find((batch) => batch.name === against));
  const clashes = $derived(sharedStarts(batches));
  const visible = $derived.by(() => {
    const matches = matcher(query);
    return batches.filter((batch) => matches(batchText(batch)));
  });
</script>

<svelte:head><title>Experiments, McNulty Bench</title></svelte:head>

<main class="pb-12" style:--table-top="calc(var(--header) + {toolbarHeight}px)">
  {#if newest}
    <div bind:offsetHeight={toolbarHeight} class="sticky top-(--header) z-20 border-b border-line bg-page">
      <div class="flex h-14 items-center gap-3 px-6">
        <h1 class="text-lg font-semibold text-ink">Experiments</h1>
        <span class="text-lg font-semibold text-dim" aria-live="polite">
          {query ? `${count(visible.length)} of ${count(batches.length)}` : count(batches.length)}
        </span>
        <div class="ml-auto">
          <SearchField
            label="Find experiments"
            placeholder="Name, suite, image, arguments or date"
            bind:value={query}
          />
        </div>
        <a
          href={batchPath(newest.name)}
          class="rounded-md bg-raised px-3 text-xs/8 font-medium text-ink inset-ring inset-ring-selected hover:bg-selected"
        >
          Open latest
        </a>
        <div class="ml-2 border-l border-line pl-5"><Wordmark /></div>
      </div>
      {#if against}
        <BaselineBar name={against} batch={baseline} onremove={() => (against = null)} />
      {/if}
      <LoadingLine />
    </div>

    {#if visible.length}
      <ExperimentTable
        batches={visible}
        {clashes}
        baseline={baseline?.name}
        bind:expanded
        onbaseline={(name: string | null) => (against = name)}
      />
    {:else}
      <Notice title="No matching experiments">
        <TextButton tone="accent" onclick={() => (query = "")}>Clear search</TextButton>
      </Notice>
    {/if}
  {:else}
    <Notice title="No batches">
      Start one with <code class="font-mono text-text">bench run</code>.
    </Notice>
  {/if}
</main>
