<script lang="ts">
  import type { Found } from "#lib/run/found.ts";
  import Markdown from "#lib/ui/markdown/Markdown.svelte";

  /** The model's summary of its reasoning. */
  let {
    text,
    found,
  }: {
    text: string;
    /** What a search found in it. */
    found?: Found;
  } = $props();
</script>

{#if text.trim()}
  <section aria-label="Reasoning" {@attach found?.reveal}><Markdown {text} /></section>
{/if}
