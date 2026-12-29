<script lang="ts">
  import type { Request } from "#lib/api/schema.ts";
  import type { Found } from "#lib/run/found.ts";
  import OpenedMessage from "#lib/run/turn/OpenedMessage.svelte";
  import RequestBodies from "./RequestBodies.svelte";

  /** What an opened request shows below its row. */
  let {
    request,
    address,
    revision,
    onpick,
    found,
  }: {
    request: Request;
    address: string;
    revision: string;
    /** Opens another request of the turn. */
    onpick: (index: number) => void;
    /** What a search found in it. */
    found?: Found;
  } = $props();

  const sample = $derived(request.sample);
</script>

<OpenedMessage sent={request.sent} {found}>
  <!-- Loaded bodies stay, so only a new start makes changed ones load. -->
  {#key [request.sent_preview, request.received_preview].join()}
    <RequestBodies
      {request}
      {address}
      {revision}
      unfolded={found !== undefined}
      onsample={sample === null ? undefined : () => onpick(sample)}
    />
  {/key}
</OpenedMessage>
