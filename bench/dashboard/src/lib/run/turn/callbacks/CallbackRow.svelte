<script lang="ts">
  import type { Callback } from "#lib/api/schema.ts";
  import MessageAddress from "#lib/run/turn/MessageAddress.svelte";
  import MessageBody from "#lib/run/turn/MessageBody.svelte";
  import MessageRow from "#lib/run/turn/MessageRow.svelte";
  import OpenedMessage from "#lib/run/turn/OpenedMessage.svelte";
  import { bytes } from "#lib/ui/format.ts";

  /** One callback of the list. Opened, it shows its whole URL and its body. */
  let {
    callback,
    start,
    host,
    open,
    onclick,
    onpick,
  }: {
    callback: Callback;
    /** When the turn started. */
    start: number;
    /** Whether to name the host, for a turn whose callbacks name several. */
    host: boolean;
    open: boolean;
    onclick: () => void;
    /** Opens another callback of the turn. */
    onpick: (index: number) => void;
  } = $props();

  const sample = $derived(callback.sample);
</script>

<MessageRow time={callback.time - start} {open} {onclick}>
  {#snippet cells()}
    <MessageAddress sent={callback} {host} />
    <span class="w-28 shrink-0 truncate text-right text-dim" title="Sender {callback.sender}">
      {callback.sender}
    </span>
    <span class="w-16 shrink-0 text-right text-dim" title="Request body">
      {callback.bytes ? bytes(callback.bytes) : ""}
    </span>
  {/snippet}
  <OpenedMessage sent={callback}>
    <MessageBody
      title="Request"
      size={callback.bytes}
      text={callback.body}
      omitted={callback.omitted}
      onsample={sample === null ? undefined : () => onpick(sample)}
    />
  </OpenedMessage>
</MessageRow>
