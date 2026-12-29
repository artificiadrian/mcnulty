<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Request } from "#lib/api/schema.ts";
  import { requestColors, requestKind } from "#lib/run/turn/message.ts";
  import MessageAddress from "#lib/run/turn/MessageAddress.svelte";
  import MessageRow from "#lib/run/turn/MessageRow.svelte";
  import { bytes, milliseconds } from "#lib/ui/format.ts";
  import { previewLabel } from "./requests";

  /** One request of the list. `children` is what it shows once opened, and exists only then. */
  let {
    request,
    start,
    host,
    open,
    alone,
    onclick,
    children,
  }: {
    request: Request;
    /** When the turn started. */
    start: number;
    /** Whether to name the host, for a turn that asked several. */
    host: boolean;
    open: boolean;
    /** Whether it is the only request of an opened group. */
    alone?: boolean;
    onclick: () => void;
    children: Snippet;
  } = $props();
</script>

<MessageRow time={request.time - start} {open} {alone} {onclick} {children}>
  {#snippet cells()}
    <span class={["w-8 shrink-0 font-medium", requestColors[requestKind(request.status)]]}>
      {request.status}
    </span>
    {#if request.sent}
      <MessageAddress sent={request.sent} {host} />
    {:else}
      <span class="min-w-0 flex-1 truncate text-dim">Unmatched response</span>
    {/if}
    <span class="hidden w-20 shrink-0 text-right text-dim xl:block" title="Saved text previews">
      {previewLabel(request)}
    </span>
    <span class="w-16 shrink-0 text-right text-dim" title="Response body">
      {request.received_bytes ? bytes(request.received_bytes) : ""}
    </span>
    <span class="w-14 shrink-0 text-right text-dim">
      {request.ms === null ? "" : milliseconds(request.ms)}
    </span>
  {/snippet}
</MessageRow>
