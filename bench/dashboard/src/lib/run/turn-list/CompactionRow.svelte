<script lang="ts">
  import FoldVertical from "@lucide/svelte/icons/fold-vertical";
  import { type Compacted, contextChange } from "#lib/run/compactions.ts";
  import { plural } from "#lib/ui/format.ts";
  import type { ListedTurn } from "./summary";
  import TurnLink from "./TurnLink.svelte";

  /** The break where a turn shortened the context: how far, and how many calls the model asked to keep. */
  let { compaction, ...listed }: ListedTurn & { compaction: Compacted } = $props();

  const context = $derived(contextChange(compaction));
</script>

<TurnLink {...listed} divides>
  <!-- The margin takes back the height of the borders. -->
  <span class="-my-px flex min-w-0 flex-1 gap-2 py-2 text-dim">
    <FoldVertical class="size-4 shrink-0" />
    <!-- In a narrow list the kept calls move to a second line. -->
    <span class="flex min-w-0 flex-wrap gap-x-3">
      <span class="text-ink">Compacted</span>
      {#if context}<span title="Context in input tokens">{context}</span>{/if}
      <span title="Kept on request">{plural(compaction.kept, "call")} kept</span>
    </span>
  </span>
</TurnLink>
