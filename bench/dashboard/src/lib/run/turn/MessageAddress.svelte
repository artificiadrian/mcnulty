<script lang="ts">
  import { type Addressed, splitUrl } from "./message";

  /** The method and URL of a request or callback, on one line of a list. */
  let {
    sent,
    host,
    followed = false,
  }: {
    /** Without a URL for a group whose requests went to many paths. */
    sent: Omit<Addressed, "url"> & { url: string | null };
    /** Whether to name the host, for a list with several. */
    host: boolean;
    /** Whether something belongs right behind the address. Otherwise it fills the row. */
    followed?: boolean;
  } = $props();

  const url = $derived(splitUrl(sent.url ?? ""));
</script>

<span class="max-w-24 min-w-12 shrink-0 truncate font-mono text-dim">{sent.method}</span>
<span class={["flex min-w-0 font-mono text-text", !followed && "flex-1"]}>
  <!-- In a narrow row the host gives way before the path. With a smaller factor the path loses a fraction of a pixel and is cut off. -->
  {#if host}<span class="min-w-0 shrink-99999 truncate text-dim">{sent.host}</span>{/if}
  {#if sent.url === null}
    <span class={["truncate font-sans text-dim", host && "ml-2"]}>many paths</span>
  {:else}
    <span class="truncate">{url.path}<span class="text-dim">{url.query}</span></span>
  {/if}
</span>
