<script lang="ts">
  /** Says that the end of a text is missing. `cut` is how much came, such as "100K of 2.5M characters". */
  let { cut }: { cut: string } = $props();
</script>

<p class="px-3 pb-2 text-xs text-dim">Cut: only the first {cut} were kept</p>
