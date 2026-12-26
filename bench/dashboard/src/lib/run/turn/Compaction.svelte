<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { cutOf } from "#lib/ui/format.ts";
  import AgentText from "#lib/ui/markdown/AgentText.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";

  /** What the model took into its new context: its notes, and the calls it asked to keep. */
  let {
    compaction,
    onjump,
  }: { compaction: NonNullable<TurnDetail["compaction"]>; onjump: (turn: number) => void } = $props();

  const { notes, kept } = $derived(compaction);
</script>

<section aria-label="Compacted" class="grid grid-cols-1 gap-2">
  <AgentText title="Notes" text={notes.text} cut={cutOf(notes)} />
  <div class="flex flex-wrap gap-x-3 text-xs/5 text-dim">
    <!-- McNulty keeps more than the model asks for, and Bench does not record what. -->
    <h3 class="font-medium text-ink" title="McNulty also keeps its last 5 calls">Kept on request</h3>
    {#each kept as { call, turn }, index (index)}
      {#if turn === null}
        <span title="Turn unknown">Call {call}</span>
      {:else}
        <TextButton tone="accent" underlined title="Turn {turn}" onclick={() => onjump(turn)}>
          Call {call}
        </TextButton>
      {/if}
    {:else}
      <span>None chosen</span>
    {/each}
  </div>
</section>
