<script lang="ts">
  import { paths, askRun, askBatch, askBatches } from "#lib/api/client.ts";
  import "../app.css";
  import favicon from "#lib/assets/favicon.svg";
  import { timeOfDay } from "#lib/ui/format.ts";
  import BatchNav from "#lib/navigation/BatchNav.svelte";
  import Wordmark from "#lib/navigation/Wordmark.svelte";
  import RunNav from "#lib/navigation/RunNav.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { resolve } from "$app/paths";
  import { navigating, page } from "$app/state";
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
      <nav
        aria-label="Breadcrumb"
        class="flex h-8 items-center gap-2 border-b border-line px-6 text-xs whitespace-nowrap text-dim"
      >
        <a href={resolve("/")} class="shrink-0 hover:text-ink">Experiments</a>
        <span aria-hidden="true" class="text-faint">/</span>
        {#if run}
          <RunNav {...run} />
        {:else}
          <BatchNav batch={page.params.batch} />
        {/if}
        <a href={resolve("/")} title="All experiments" class="ml-auto shrink-0 pl-4"><Wordmark /></a>
      </nav>
    {/if}
    {#if stale}
      <p role="alert" class="border-t border-line bg-trouble/10 px-6 py-2 text-xs text-trouble">
        {stale.message}. Showing data from {timeOfDay(stale.answered)}.
      </p>
    {/if}
    {#if navigating.to}
      <div
        role="progressbar"
        aria-label="Loading"
        class="absolute inset-x-0 -bottom-px h-px animate-wait bg-accent"
      ></div>
    {/if}
  </header>
  {@render children()}
</div>
