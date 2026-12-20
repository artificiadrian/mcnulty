<script lang="ts">
  import { navigating } from "$app/state";
</script>

{#if navigating.to}
  <div
    role="progressbar"
    aria-label="Loading"
    class="absolute inset-x-0 bottom-0 h-px animate-wait bg-accent"
  ></div>
{/if}
