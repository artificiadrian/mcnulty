<script lang="ts">
  import { splitThought } from "./contents";

  /** The model's summary of its reasoning. */
  let { text }: { text: string } = $props();

  const parts = $derived(splitThought(text));
</script>

{#if parts.length}
  <section aria-label="Reasoning" class="grid max-w-2xl gap-1 wrap-anywhere whitespace-pre-wrap">
    {#each parts as { title, text }, index (index)}
      <p class={title && "font-medium text-ink"}>{title ?? text}</p>
    {/each}
  </section>
{/if}
