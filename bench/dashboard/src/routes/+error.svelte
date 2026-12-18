<script lang="ts">
  import Notice from "#lib/parts/Notice.svelte";
  import { refreshAll } from "$app/navigation";
  import { page } from "$app/state";

  const away = $derived(page.status === 503);

  $effect(() => {
    if (!away) return;
    const timer = setInterval(() => void refreshAll(), 2000);
    return () => clearInterval(timer);
  });
</script>

<svelte:head><title>{page.error?.message ?? "Error"}, McNulty Bench</title></svelte:head>

<Notice title={page.route.id ? (page.error?.message ?? "Page error") : "Page not found"}>
  {#if away}
    Start it with <code class="font-mono text-text">bench watch</code>.
  {:else if page.status === 500}
    Rebuild the page with <code class="font-mono text-text">pnpm --dir dashboard build</code>.
  {/if}
</Notice>
