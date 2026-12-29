<script lang="ts">
  import type { Output } from "#lib/api/schema.ts";
  import { compact, cutOf, duration, startsFolded } from "#lib/ui/format.ts";
  import type { Found } from "#lib/run/found.ts";
  import LongText from "#lib/ui/LongText.svelte";
  import Value from "#lib/ui/Value.svelte";

  /** What a call printed, or why nothing is here. */
  let {
    output,
    matched,
    running,
    found,
  }: {
    output: Output | null;
    /** Whether the call that printed it is known and stands above. */
    matched: boolean;
    /** For how many seconds the turn's code has run, or null once it ended. */
    running: number | null;
    /** What a search found in it. */
    found?: Found;
  } = $props();

  const cut = $derived(output ? cutOf(output) : undefined);
</script>

{#snippet exit()}
  {#if output && output.exit !== null}<span class="text-text">exit {output.exit}</span>{/if}
{/snippet}

<!-- The background shows through the sticky "Show less" of the text directly inside. -->
<div {@attach found?.reveal} class={["bg-output", matched && "border-t border-line"]}>
  {#if output?.chars}
    <h3 class="flex gap-3 px-3 pt-2 text-xs text-dim">
      {matched ? "Output" : "Unmatched output"}
      {@render exit()}
      {#if cut || startsFolded(output.text, output.lines)}<span>{compact(output.chars)} characters</span>{/if}
    </h3>
    <LongText text={output.text} lines={output.lines} {cut} open={found !== undefined} />
  {:else}
    <p class="flex gap-3 px-3 py-1 text-xs text-dim">
      {#if output}
        No output {@render exit()}
      {:else if running !== null}
        <span>Running for <Value text={duration(running)} /></span>
      {:else}
        Output not recorded
      {/if}
    </p>
  {/if}
</div>
