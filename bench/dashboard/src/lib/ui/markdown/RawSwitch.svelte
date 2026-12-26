<script lang="ts">
  /** Changes a text between its formatted form and its exact characters. */
  let { raw = $bindable() }: { raw: boolean } = $props();
</script>

<button
  type="button"
  aria-pressed={raw}
  onclick={() => (raw = !raw)}
  class={[
    "h-6 shrink-0 rounded-sm px-2 text-xs",
    raw ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
  ]}
>
  Raw
</button>
