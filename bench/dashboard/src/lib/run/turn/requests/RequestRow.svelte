<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Request } from "#lib/api/schema.ts";
  import { bytes, milliseconds, offset } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";
  import { previewLabel, requestColors, requestKind, splitUrl } from "./requests";

  /** One request of the list. `children` is what it shows once opened, and exists only then. */
  let {
    request,
    start,
    host,
    open,
    onselect,
    children,
  }: {
    request: Request;
    /** When the turn started. */
    start: number;
    /** Whether to name the host, for a turn that asked several. */
    host: boolean;
    open: boolean;
    onselect: (index: number) => void;
    children: Snippet;
  } = $props();

  const sent = $derived(request.sent);
</script>

<li class="border-line not-first:border-t">
  <button
    type="button"
    aria-expanded={open}
    onclick={() => onselect(request.index)}
    class={[
      "flex h-7 w-full items-center gap-3 px-3 text-left -outline-offset-2 hover:bg-hover",
      open && "bg-raised",
    ]}
  >
    <span class="w-12 shrink-0 text-right text-dim"><Value text={offset(request.time - start)} /></span>
    <span class={["w-8 shrink-0 font-medium", requestColors[requestKind(request.status)]]}>
      {request.status}
    </span>
    {#if sent}
      {@const { path, query } = splitUrl(sent.url)}
      <span class="w-12 shrink-0 font-mono text-dim">{sent.method}</span>
      <span class="min-w-0 flex-1 truncate font-mono text-text">
        {#if host}<span class="text-dim">{sent.host}</span>{/if}{path}<span class="text-dim">
          {query}
        </span>
      </span>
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
  </button>
  {#if open}{@render children()}{/if}
</li>
