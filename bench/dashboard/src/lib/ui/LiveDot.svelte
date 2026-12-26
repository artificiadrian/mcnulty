<script lang="ts">
  /** Marks what is running or kept up to date. */
  let { on = true }: { on?: boolean } = $props();
</script>

<span class={["size-2 rounded-full", on ? "bg-accent" : "bg-faint"]}></span>
