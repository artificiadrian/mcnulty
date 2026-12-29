<script lang="ts">
  import type { Snippet } from "svelte";
  import { askSearch, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { Hit } from "#lib/api/schema.ts";
  import SearchField from "#lib/ui/SearchField.svelte";
  import Hits from "./Hits.svelte";

  /** Finds a text anywhere in a run. The results stand in place of `children` until the field is empty again. */
  let {
    address,
    turns,
    onopen,
    children,
  }: {
    /** The run's address. */
    address: string;
    /** How many turns the run has. In a live run, each new one may bring more results. */
    turns: number;
    onopen: (hit: Hit, text: string) => void;
    children: Snippet;
  } = $props();

  /** How long the reader must stop typing before the search starts, in milliseconds. */
  const pause = 250;

  let text = $state("");
  /** The text that is searched for. */
  let sought = $state("");
  const typed = $derived(text.trim() ? text : "");

  $effect(() => {
    const next = typed;
    const timer = setTimeout(() => (sought = next), next ? pause : 0);
    return () => clearTimeout(timer);
  });

  const result = new Latest(askSearch, () =>
    sought ? { subject: sought, version: String(turns), url: paths.search(address, sought) } : null,
  );
</script>

<div class="flex h-10 shrink-0 items-center border-b border-line px-2">
  <SearchField label="Search the run" placeholder="Search the run" bind:value={text} wide />
</div>
{#if typed}
  <Hits
    text={sought}
    result={result.data}
    loading={result.loading || typed !== sought}
    failed={result.failed}
    onretry={result.retry}
    onopen={(hit: Hit) => onopen(hit, sought)}
  />
{:else}
  {@render children()}
{/if}
