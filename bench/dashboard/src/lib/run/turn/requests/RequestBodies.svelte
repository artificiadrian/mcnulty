<script lang="ts">
  import { askRequest, paths } from "#lib/api/client.ts";
  import type { Bodies, Request } from "#lib/api/schema.ts";
  import MessageBody from "#lib/run/turn/MessageBody.svelte";

  /**
   * An opened request's bodies, loaded once. While a run is live its turn's `revision` keeps changing: loaded
   * bodies stay, and a failed load is tried again.
   */
  let {
    request,
    address,
    revision,
    unfolded,
    onsample,
  }: {
    request: Request;
    address: string;
    revision: string;
    /** Whether long bodies start unfolded. */
    unfolded: boolean;
    onsample?: () => void;
  } = $props();

  const url = $derived(
    request.sent_preview || request.received_preview
      ? paths.detail(address, revision, `/requests/${request.id}`)
      : null,
  );
  let bodies = $state.raw<Bodies>();
  let missing = $state<string>();
  const failed = $derived(missing === url);

  $effect(() => {
    if (bodies || !url) return;
    const requested = url;
    let gone = false;
    askRequest(fetch, requested).then(
      (data) => {
        if (!gone) bodies = data;
      },
      () => {
        if (!gone) missing = requested;
      },
    );
    return () => {
      gone = true;
    };
  });
</script>

<div class={["grid gap-3", request.sent?.bytes && "grid-cols-2"]}>
  {#if request.sent?.bytes}
    <MessageBody
      title="Request"
      size={request.sent.bytes}
      text={request.sent_preview ? (bodies?.sent ?? null) : ""}
      omitted={request.sent.omitted}
      onsample={request.received_omitted === "alike" ? undefined : onsample}
      {failed}
      {unfolded}
    />
  {/if}
  <MessageBody
    title="Response"
    status={request.status}
    type={request.type}
    size={request.received_bytes}
    text={request.received_preview ? (bodies?.received ?? null) : ""}
    omitted={request.received_omitted}
    {onsample}
    {failed}
    {unfolded}
  />
</div>
