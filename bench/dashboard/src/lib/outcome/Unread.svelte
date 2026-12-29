<script lang="ts">
  /** Stands for a fact whose timeline the server still reads. `wide` fills its place, as for a strip. */
  let { wide = false }: { wide?: boolean } = $props();
</script>

<span
  role="img"
  aria-label="Reading timeline"
  title="Reading timeline"
  class={[
    "inline-block h-2 animate-pulse rounded-xs bg-line align-middle motion-reduce:animate-none",
    wide ? "w-full" : "w-6",
  ]}
></span>
