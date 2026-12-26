<script lang="ts">
  import Blocks from "./Blocks.svelte";
  import { parseMarkdown } from "./parse";
  import ExactText from "#lib/ui/ExactText.svelte";

  /** Markdown from an agent that reads attacked websites. A text that cannot be parsed shows its characters. */
  let { text }: { text: string } = $props();

  const blocks = $derived(parseMarkdown(text));
</script>

<div class="wrap-break-word">
  {#if blocks}<Blocks {blocks} />{:else}<ExactText {text} />{/if}
</div>
