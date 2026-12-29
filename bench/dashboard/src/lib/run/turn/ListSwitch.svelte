<script lang="ts">
  import Toggle from "#lib/ui/Toggle.svelte";

  /** Chooses between similar requests or callbacks on one row, and each on its own in order of time. */
  let { grouped = $bindable() }: { grouped: boolean } = $props();
</script>

<div role="group" aria-label="View" class="flex">
  <Toggle pressed={grouped} onclick={() => (grouped = true)}>Groups</Toggle>
  <Toggle pressed={!grouped} onclick={() => (grouped = false)}>By time</Toggle>
</div>
