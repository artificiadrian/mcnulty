<script lang="ts">
  import Markdown from "#lib/ui/markdown/Markdown.svelte";

  /** The model's summary of its reasoning. */
  let { text }: { text: string } = $props();
</script>

{#if text.trim()}
  <section aria-label="Reasoning"><Markdown {text} /></section>
{/if}
