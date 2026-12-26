<script lang="ts">
  import type { Request } from "#lib/api/schema.ts";
  import RequestBodies from "./RequestBodies.svelte";

  /** What an opened request shows below its row. */
  let { request, address, revision }: { request: Request; address: string; revision: string } = $props();

  const sent = $derived(request.sent);

  /** Bring a request that was opened from the bars into view. */
  function reveal(element: HTMLElement) {
    element.scrollIntoView({ block: "nearest" });
  }
</script>

<div {@attach reveal} class="grid gap-3 border-t border-line bg-raised/50 p-3">
  {#if sent}
    <p class="font-mono wrap-anywhere text-ink">
      {sent.method}
      {sent.host}{sent.url}
    </p>
  {:else}
    <p class="text-dim">Request method and URL unavailable</p>
  {/if}
  <!-- Loaded bodies stay, so only a new start makes changed ones load. -->
  {#key [request.sent_preview, request.received_preview].join()}
    <RequestBodies {request} {address} {revision} />
  {/key}
</div>
