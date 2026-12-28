<script lang="ts">
  import type { Omission } from "#lib/api/schema.ts";
  import { bytes } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import { cutBody, layOut, requestColors, requestKind } from "./message";
  import PartHeading from "./PartHeading.svelte";

  /** The body of a request, its response or a callback, or why it is not here. */
  let {
    title,
    status,
    type = "",
    size,
    text,
    omitted,
    failed = false,
  }: {
    title: "Request" | "Response";
    /** The response's status. */
    status?: number;
    /** The content type, or empty when unknown. */
    type?: string;
    /** The size of the whole body in bytes. */
    size: number;
    /** The start of the body: null while it loads, empty when it was not saved. */
    text: string | null;
    omitted: Omission | null;
    /** Whether the text could not load. */
    failed?: boolean;
  } = $props();

  const omissions: Record<Omission, string> = {
    binary: "Binary, not saved",
    limit: "Not saved, run's body limit reached",
  };
</script>

<section aria-label="{title} body" class="min-w-0">
  <PartHeading {title} level={4} over="text">
    {#if status !== undefined}<span class={requestColors[requestKind(status)]}>{status}</span>{/if}
    {#if type}<span class="truncate font-mono text-dim">{type}</span>{/if}
    <span class="text-dim">{size ? bytes(size) : "no body"}</span>
  </PartHeading>
  {#if !size}
    <!-- The heading already says "no body". -->
  {:else if text === null}
    <p class="text-dim">{failed ? "Preview unavailable" : "Loading"}</p>
  {:else if !text}
    <p class="text-dim">{omitted ? omissions[omitted] : "Not saved"}</p>
  {:else}
    <Frame><LongText text={layOut(text, type)} cut={cutBody(text, size)} /></Frame>
  {/if}
</section>
