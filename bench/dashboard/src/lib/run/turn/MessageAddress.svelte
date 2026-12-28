<script lang="ts">
  import { type Addressed, splitUrl } from "./message";

  /** The method and URL of a request or callback, on one line of a list. */
  let {
    sent,
    host,
  }: {
    sent: Addressed;
    /** Whether to name the host, for a list with several. */
    host: boolean;
  } = $props();

  const url = $derived(splitUrl(sent.url));
</script>

<span class="max-w-24 min-w-12 shrink-0 truncate font-mono text-dim">{sent.method}</span>
<span class="min-w-0 flex-1 truncate font-mono text-text">
  {#if host}<span class="text-dim">{sent.host}</span>{/if}{url.path}<span class="text-dim">
    {url.query}
  </span>
</span>
