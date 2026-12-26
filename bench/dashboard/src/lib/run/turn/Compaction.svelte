<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { cutOf } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";

  /** What the model kept when it shortened its context: its notes and the numbers of some calls. */
  let { compaction }: { compaction: NonNullable<TurnDetail["compaction"]> } = $props();

  const { notes, kept } = $derived(compaction);
</script>

<section aria-label="Context shortened" class="text-xs">
  <Frame>
    <h3 class="px-3 pt-2 font-medium text-ink">Context shortened</h3>
    <LongText text={notes.text} lines={notes.lines} cut={cutOf(notes)} strong />
    <p class="px-3 pb-2 text-dim">
      Calls kept: {kept.map(({ call }) => call).join(", ") || "none"}
    </p>
  </Frame>
</section>
