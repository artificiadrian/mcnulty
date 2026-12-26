<script lang="ts">
  import type { BatchState } from "#lib/api/schema.ts";
  import { batchStates } from "#lib/batches/batches.ts";
  import { batchPath, here } from "#lib/navigation/here.svelte.ts";
  import { sections } from "#lib/navigation/view.ts";
  import Tab from "#lib/ui/Tab.svelte";
  import BaselineSelect from "./BaselineSelect.svelte";

  /** The views of a batch, with the choice of a baseline and the state of the batch at the end. */
  let { batch, state, errors }: { batch: string; state: BatchState; errors: number } = $props();

  const section = $derived(here.view.section);
</script>

<nav
  aria-label="Batch views"
  class="sticky top-(--header) z-30 flex h-10 items-center gap-6 border-b border-line bg-page px-6 text-sm"
>
  <div class="flex h-full gap-6 font-medium">
    {#each sections as item (item)}
      <Tab href={batchPath(batch, { section: item })} selected={section === item}>
        {item[0]?.toUpperCase()}{item.slice(1)}
        {#if item === "errors"}<span class={["text-xs", errors && "text-errored"]}>{errors}</span>{/if}
      </Tab>
    {/each}
  </div>
  {#if section === "compare"}
    <div class="ml-auto flex min-w-0 items-center gap-2"><BaselineSelect {batch} /></div>
  {/if}
  <span class={["shrink-0 text-xs text-dim", section !== "compare" && "ml-auto"]}>{batchStates[state]}</span>
</nav>
