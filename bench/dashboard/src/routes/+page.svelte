<script lang="ts">
  import Notice from "#lib/parts/Notice.svelte";
</script>

<svelte:head><title>McNulty Bench</title></svelte:head>

<!-- The first batch that appears opens by itself, because the layout asks for the list again. -->
<Notice title="No batches">
  Start one with <code class="font-mono text-text">bench run</code>.
</Notice>
