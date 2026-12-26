<script lang="ts">
  import { resolve } from "$app/paths";
  import BatchCrumb from "./BatchCrumb.svelte";
  import RunCrumb from "./RunCrumb.svelte";
  import Wordmark from "./Wordmark.svelte";

  /** The way from the experiments to the open batch or run. */
  let { batch, run }: { batch: string; run: { task: string; attempt: number } | null } = $props();
</script>

<nav
  aria-label="Breadcrumb"
  class="flex h-8 items-center gap-2 border-b border-line px-6 text-xs whitespace-nowrap text-dim"
>
  <a href={resolve("/")} class="shrink-0 hover:text-ink">Experiments</a>
  <span aria-hidden="true" class="text-faint">/</span>
  {#if run}
    <RunCrumb {batch} {...run} />
  {:else}
    <BatchCrumb {batch} />
  {/if}
  <a href={resolve("/")} title="All experiments" class="ml-auto shrink-0 pl-4"><Wordmark /></a>
</nav>
