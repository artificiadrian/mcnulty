<script lang="ts">
  import type { Output } from "#lib/api/schema.ts";
  import { compact, cutOf, duration } from "#lib/ui/format.ts";
  import LongText from "#lib/ui/LongText.svelte";
  import Value from "#lib/ui/Value.svelte";

  /** What a call printed, or why nothing is here. */
  let {
    output,
    matched,
    running,
  }: {
    output: Output | null;
    /** Whether the call that printed it is known and stands above. */
    matched: boolean;
    /** For how many seconds the turn's code has run, or null once it ended. */
    running: number | null;
  } = $props();
</script>

<!-- The background shows through the sticky "Show less" of the text directly inside. -->
<div class={["bg-output", matched && "border-t border-line"]}>
  {#if output?.chars}
    <h3 class="px-3 pt-2 text-xs text-dim">
      {matched ? "Output" : "Unmatched output"} · {compact(output.chars)} characters
    </h3>
    <LongText text={output.text} lines={output.lines} cut={cutOf(output)} />
  {:else}
    <p class="px-3 py-1 text-xs text-dim">
      {#if output}
        No output
      {:else if running !== null}
        Running for <Value text={duration(running)} />
      {:else}
        Output not recorded
      {/if}
    </p>
  {/if}
</div>
