<script lang="ts">
  import { count, lineCount } from "../../ui/format";
  import LongText from "./LongText.svelte";

  let { label, text, strong = false }: { label: string; text: string; strong?: boolean } = $props();

  const lines = $derived(lineCount(text));
</script>

<section aria-label={label}>
  <header class="flex h-6 items-center gap-2 text-xs">
    <h3 class="font-medium text-ink">{label}</h3>
    {#if lines > 1}<span class="text-dim">{count(lines)} lines</span>{/if}
  </header>
  <div class="overflow-clip rounded-md border border-line bg-page"><LongText {text} {strong} /></div>
</section>
