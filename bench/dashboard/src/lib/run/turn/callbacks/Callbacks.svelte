<script lang="ts">
  import type { Callback } from "#lib/api/schema.ts";
  import PartHeading from "#lib/run/turn/PartHeading.svelte";
  import Frame from "#lib/ui/Frame.svelte";
  import CallbackRow from "./CallbackRow.svelte";
  import { countShown } from "./callbacks";

  /** The requests that the target sent to the agent during a turn, with their times after `start`. */
  let {
    callbacks,
    total,
    start,
  }: {
    /** The first callbacks of the turn. */
    callbacks: Callback[];
    /** How many the turn has. */
    total: number;
    start: number;
  } = $props();

  let opened = $state<number | null>(null);
  const hosts = $derived(new Set(callbacks.map(({ host }) => host)).size);
</script>

<section aria-label="Callbacks">
  <PartHeading title="Callbacks" over="list" hint="Approximate turn, assigned by time">
    <span class="text-dim">{countShown(callbacks.length, total)}</span>
  </PartHeading>
  <Frame>
    <ol class="text-xs">
      <!-- Later callbacks only append, so an index keeps its callback while a run is live. -->
      {#each callbacks as callback, index (index)}
        <CallbackRow
          {callback}
          {start}
          host={hosts > 1}
          open={opened === index}
          onclick={() => (opened = opened === index ? null : index)}
          onpick={(sample: number) => (opened = sample)}
        />
      {/each}
    </ol>
  </Frame>
</section>
