<script lang="ts">
  import Unplug from "@lucide/svelte/icons/unplug";

  /** Marks target outages. Without `times` it marks one turn. */
  let { times }: { times?: number } = $props();
</script>

<span
  class="inline-flex shrink-0 items-center gap-1 text-trouble"
  role="img"
  aria-label={times ? `Target down ${times}×` : "Target down"}
  title={times ? `Target down ${times}×` : "Target down"}
>
  <Unplug class="size-3" strokeWidth={2.5} />{#if times}{times}{/if}
</span>
