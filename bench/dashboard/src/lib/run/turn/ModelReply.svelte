<script lang="ts">
  import { count, lineCount } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import PartHeading from "./PartHeading.svelte";

  /** The text that the model wrote beside its calls or instead of them. */
  let { text }: { text: string } = $props();

  const lines = $derived(lineCount(text));
</script>

<section aria-label="Model reply">
  <PartHeading title="Model reply" over="text">
    {#if lines > 1}<span class="text-dim">{count(lines)} lines</span>{/if}
  </PartHeading>
  <Frame><LongText {text} strong /></Frame>
</section>
