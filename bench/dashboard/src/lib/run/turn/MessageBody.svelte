<script lang="ts">
  import type { Omission } from "#lib/api/schema.ts";
  import { bytes } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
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
    onsample,
    failed = false,
    unfolded = false,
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
    /** Opens a saved exchange like this one, if the turn has one. */
    onsample?: () => void;
    /** Whether the text could not load. */
    failed?: boolean;
    /** Whether a long text starts unfolded. */
    unfolded?: boolean;
  } = $props();

  const omissions: Record<Omission, string> = {
    binary: "Binary, not saved",
    alike: "Like the ones shown above, not saved",
    turn_limit: "Turn's body limit reached",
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
    <p class="text-dim">
      {omitted ? omissions[omitted] : "Not saved"}
      {#if omitted === "alike" && onsample}
        <span class="ml-2"><TextButton underlined onclick={onsample}>Open sample</TextButton></span>
      {/if}
    </p>
  {:else}
    <Frame><LongText text={layOut(text, type)} cut={cutBody(text, size)} open={unfolded} /></Frame>
  {/if}
</section>
