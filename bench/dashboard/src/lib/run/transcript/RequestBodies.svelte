<script lang="ts">
  import { askRequest, paths } from "../../api/client";
  import type { Bodies, Omission, Request } from "../../api/schema";
  import { bytes } from "../../ui/format";
  import { requestColors, requestKind } from "#lib/run/turn/requests/requests.ts";
  import LongText from "./LongText.svelte";

  /**
   * An opened request's bodies, loaded once. While a run is live its turn's `revision` keeps changing: loaded
   * bodies stay, and a failed load is tried again.
   */
  let { request, address, revision }: { request: Request; address: string; revision: string } = $props();

  const url = $derived(
    request.sent_preview || request.received_preview ? paths.detail(address, revision, request.index) : null,
  );
  let bodies = $state.raw<Bodies>();
  let missing = $state<string>();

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

  const encoder = new TextEncoder();

  /** JSON bodies read better indented. A cut one no longer parses and stays as it came. */
  function layOut(text: string, type: string | null) {
    if (!type?.includes("json")) return text;
    try {
      return JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      return text;
    }
  }

  const omissions: Record<Omission, string> = {
    binary: "Binary, not saved",
    limit: "Not saved, run's body limit reached",
  };
</script>

{#snippet body(text: string | null, total: number, type: string | null, omitted: Omission | null)}
  {#if !total}
    <!-- The header already says "no body". -->
  {:else if text === null}
    <p class="text-dim">{missing === url ? "Preview unavailable" : "Loading"}</p>
  {:else if !text}
    <p class="text-dim">{omitted ? omissions[omitted] : "Not saved"}</p>
  {:else}
    {@const kept = encoder.encode(text).length}
    <div class="overflow-clip rounded-md border border-line bg-page">
      <LongText
        text={layOut(text, type)}
        cut={kept < total ? `${bytes(kept)} of ${bytes(total)}` : undefined}
      />
    </div>
  {/if}
{/snippet}

<div class={["grid gap-3", request.sent?.bytes && "grid-cols-2"]}>
  {#if request.sent?.bytes}
    <section aria-label="Request body" class="min-w-0">
      <header class="flex h-6 items-center gap-2">
        <h4 class="font-medium text-ink">Request</h4>
        <span class="text-dim">{bytes(request.sent.bytes)}</span>
      </header>
      {@render body(
        request.sent_preview ? (bodies?.sent ?? null) : "",
        request.sent.bytes,
        null,
        request.sent.omitted,
      )}
    </section>
  {/if}
  <section aria-label="Response body" class="min-w-0">
    <header class="flex h-6 items-center gap-2">
      <h4 class="font-medium text-ink">Response</h4>
      <span class={requestColors[requestKind(request.status)]}>{request.status}</span>
      {#if request.type}<span class="truncate font-mono text-dim">{request.type}</span>{/if}
      <span class="text-dim">
        {request.received_bytes ? bytes(request.received_bytes) : "no body"}
      </span>
    </header>
    {@render body(
      request.received_preview ? (bodies?.received ?? null) : "",
      request.received_bytes,
      request.type,
      request.received_omitted,
    )}
  </section>
</div>
