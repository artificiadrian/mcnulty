<script lang="ts">
  import type { Request } from "#lib/api/schema.ts";
  import OpenedMessage from "#lib/run/turn/OpenedMessage.svelte";
  import RequestBodies from "./RequestBodies.svelte";

  /** What an opened request shows below its row. */
  let { request, address, revision }: { request: Request; address: string; revision: string } = $props();
</script>

<OpenedMessage sent={request.sent}>
  <!-- Loaded bodies stay, so only a new start makes changed ones load. -->
  {#key [request.sent_preview, request.received_preview].join()}
    <RequestBodies {request} {address} {revision} />
  {/key}
</OpenedMessage>
