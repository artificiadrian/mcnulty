<script lang="ts">
  import { paths, askRun, askBatch, askBatches } from "#lib/api/client.ts";
  import "../app.css";
  import favicon from "#lib/assets/favicon.svg";
  import { timeOfDay } from "#lib/ui/format.ts";
  import Breadcrumb from "#lib/navigation/Breadcrumb.svelte";
  import LoadingLine from "#lib/navigation/LoadingLine.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { page } from "$app/state";
  import type { LayoutProps } from "./$types";

  let { children }: LayoutProps = $props();

  /** Batch pages stick their filters below the header, whose height changes with its content. */
  let headerHeight = $state(0);

  const run = $derived.by(() => {
    const { batch, task, attempt } = page.params;
    return batch && task && attempt ? { batch, task, attempt } : null;
  });

  const stale = $derived.by(() => {
    const address = page.data.address;
    if (!address) return askBatches.stale(paths.batches);
    return run ? askRun.stale(address) : askBatch.stale(address);
  });

  poll(
    () => paths.batches,
    () => (askBatches.stale(paths.batches) ? 2000 : 10_000),
  );
</script>

<svelte:head><link rel="icon" href={favicon} /></svelte:head>

<!-- A run fills the window and scrolls inside its lists; a batch scrolls as a page. -->
<div class={["flex min-h-dvh flex-col", run && page.data.run && "h-dvh"]} style:--header="{headerHeight}px">
  <header class="sticky top-0 z-30 shrink-0 bg-page" bind:offsetHeight={headerHeight}>
    {#if page.params.batch}
      <Breadcrumb batch={page.params.batch} {run} />
    {/if}
    {#if stale}
      <p role="alert" class="border-t border-line bg-trouble/10 px-6 py-2 text-xs text-trouble">
        {stale.message}. Showing data from {timeOfDay(stale.answered)}.
      </p>
    {/if}
    {#if page.params.batch}<LoadingLine />{/if}
  </header>
  {@render children()}
</div>
