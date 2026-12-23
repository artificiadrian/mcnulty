<script lang="ts">
  import { askRequest, paths, type RequestPage } from "../../api/client";
  import { bytes, count, milliseconds, offset } from "../../ui/format";
  import type { Omission, Request, RequestBars, StatusCounts } from "../../api/schema";
  import { countRequests, loudness, previewRows, requestKind } from "../timeline";
  import Value from "../../ui/Value.svelte";
  import LongText from "./LongText.svelte";

  /** One page of a turn's web requests. `address` is the turn's, below which each request's bodies load when opened. */
  let {
    requests,
    chart,
    statuses,
    page,
    onpage,
    loading,
    start,
    address,
    revision,
  }: {
    requests: Request[];
    chart: RequestBars;
    statuses: StatusCounts;
    page: RequestPage;
    onpage: (page: RequestPage) => void;
    loading: boolean;
    start: number;
    address: string;
    revision: string;
  } = $props();

  const portion = 100;
  const barHeight = 28;

  /** While a run is live, a late request can shift the others. The row tells whether an index still means the same one. */
  let selection = $state.raw<{ index: number; row: string | null } | null>(null);
  const opened = $derived.by(() => {
    const row = requests.find((request) => request.index === selection?.index);
    return row && (selection?.row === null || selection?.row === identify(row)) ? row : null;
  });
  const open = $derived(opened?.index ?? null);

  function identify({ time, status, ms }: Request) {
    return [time, status, ms].join();
  }

  function select(index: number) {
    const row = requests.find((request) => request.index === index);
    selection = open === index ? null : { index, row: row ? identify(row) : null };
  }

  let width = $state(0);

  const preview = $derived.by(() => {
    if (!opened?.sent_preview && !opened?.received_preview) return null;
    const { index } = opened;
    return { key: [address, index, opened.sent_preview, opened.received_preview].join("/"), index };
  });
  let result = $state.raw<{ key: string; data: { sent: string; received: string } }>();
  let missing = $state<string>();
  const url = $derived(preview && paths.detail(address, revision, preview.index));
  const bodies = $derived(result?.key === preview?.key ? result?.data : undefined);

  $effect(() => {
    if (!preview || bodies || !url) return;
    const { key } = preview;
    const requested = url;
    let gone = false;
    askRequest(fetch, requested).then(
      (data) => {
        if (!gone) result = { key, data };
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

  function previewLabel(request: Request) {
    if (request.sent_preview) return request.received_preview ? "Both" : "Request";
    if (request.received_preview) return "Response";
    return request.received_bytes || request.sent?.bytes ? "No preview" : "";
  }

  function splitUrl(url: string) {
    const at = url.indexOf("?");
    return at < 0 ? { path: url, query: "" } : { path: url.slice(0, at), query: url.slice(at) };
  }
  const total = $derived(countRequests(statuses));
  const errors = $derived(countRequests(statuses, 4));
  const cut = $derived(page.limit === previewRows && total > page.limit);
  const rest = $derived((page.errorsOnly ? errors : total - page.first) - requests.length);
  const slowest = $derived(chart.bars.reduce((max, bar) => Math.max(max, bar.ms ?? 0), 1));
  const hosts = $derived(new Set(requests.flatMap(({ sent }) => (sent ? [sent.host] : []))).size);
  const pitch = $derived(Math.min(10, width / chart.bars.length));

  const bars = $derived.by(() => {
    const paths = { calm: "", refused: "", failed: "" };
    chart.bars.forEach(({ ms, status }, index) => {
      const height = Math.max(2, loudness(ms ?? 0, slowest) * barHeight);
      const bar = pitch > 3 ? pitch - 1.5 : pitch * 0.75;
      paths[requestKind(status)] +=
        `M${(index * pitch).toFixed(2)} ${(barHeight - height).toFixed(1)}h${bar.toFixed(2)}V${barHeight}h-${bar.toFixed(2)}z`;
    });
    return paths;
  });

  const colors = { calm: "text-dim", refused: "text-ink", failed: "text-trouble" };

  function show(event: MouseEvent & { currentTarget: SVGSVGElement }) {
    const bar = Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left) / pitch);
    if (!chart.bars[bar]) return;
    const index = bar * chart.size;
    if (page.errorsOnly || index < page.first || index >= page.first + page.limit)
      onpage({ first: index < portion ? 0 : index, limit: portion, errorsOnly: false });
    select(index);
  }

  const tab = "h-6 rounded-sm px-2";

  /** Bring a request that was opened from the bars into view. */
  function reveal(element: HTMLElement) {
    element.scrollIntoView({ block: "nearest" });
  }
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

<section aria-label="Requests">
  <header class="flex h-7 items-center gap-2 text-xs">
    <h3 class="font-medium text-ink">Requests</h3>
    <span class="text-dim">{count(total)}</span>
    <span class="text-faint" title="Assigned to turns by time">Approximate turn</span>
    {#each Object.entries(statuses) as [name, times] (name)}
      <span class="ml-2 text-faint">{name}</span>
      <span class={name === "5xx" ? "text-trouble" : "text-text"}>{count(times)}</span>
    {/each}
    {#if !cut && errors && errors < total}
      <button
        type="button"
        aria-pressed={page.errorsOnly}
        onclick={() => onpage({ first: 0, limit: portion, errorsOnly: !page.errorsOnly })}
        disabled={loading}
        class={[
          tab,
          "ml-auto",
          page.errorsOnly ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
        ]}
      >
        Errors only <span class={page.errorsOnly ? "text-accent" : "text-text"}>{count(errors)}</span>
      </button>
    {/if}
  </header>

  {#if !cut && total >= 12}
    <div class="mb-2 flex gap-2 text-xs/4 text-dim">
      <div class="min-w-0 flex-1" bind:clientWidth={width}>
        <!-- The rows below are buttons for the same requests. -->
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
        <svg
          {width}
          height={barHeight}
          class="block cursor-pointer"
          role="img"
          aria-label="Response time of each request in order, the longest {milliseconds(slowest)}"
          onclick={show}
        >
          <rect {width} height={barHeight} class="fill-transparent" />
          <path d={bars.calm} class="fill-faint" />
          <path d={bars.refused} class="fill-text" />
          <path d={bars.failed} class="fill-trouble" />
          {#if open !== null}
            <rect
              x={Math.floor(open / chart.size) * pitch - 1}
              width={pitch}
              height={barHeight}
              class="fill-accent/40"
            />
          {/if}
        </svg>
      </div>
      <span class="w-24 shrink-0">Response time, up to {milliseconds(slowest)}</span>
    </div>
  {/if}

  <ol class="overflow-hidden rounded-md border border-line bg-page text-xs">
    {#if page.first}
      <li>
        <button
          type="button"
          onclick={() => onpage({ first: 0, limit: portion, errorsOnly: false })}
          disabled={loading}
          class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
        >
          Back to the first request
        </button>
      </li>
    {/if}
    {#each requests as request (request.index)}
      {@const index = request.index}
      {@const expanded = open === index}
      {@const color = colors[requestKind(request.status)]}
      {@const sent = request.sent}
      <li class="border-line not-first:border-t">
        <button
          type="button"
          aria-expanded={expanded}
          onclick={() => select(index)}
          class={[
            "flex h-7 w-full items-center gap-3 px-3 text-left -outline-offset-2 hover:bg-hover",
            expanded && "bg-raised",
          ]}
        >
          <span class="w-12 shrink-0 text-right text-dim"><Value text={offset(request.time - start)} /></span>
          <span class={["w-8 shrink-0 font-medium", color]}>
            {request.status}
          </span>
          {#if sent}
            {@const { path, query } = splitUrl(sent.url)}
            <span class="w-12 shrink-0 font-mono text-dim">{sent.method}</span>
            <span class="min-w-0 flex-1 truncate font-mono text-text">
              {#if hosts > 1}<span class="text-dim">{sent.host}</span>{/if}{path}<span class="text-faint">
                {query}
              </span>
            </span>
          {:else}
            <span class="min-w-0 flex-1 truncate text-dim">Unmatched response</span>
          {/if}
          <span class="w-20 shrink-0 text-right text-dim" title="Saved text previews">
            {previewLabel(request)}
          </span>
          <span class="w-16 shrink-0 text-right text-dim" title="Response body">
            {request.received_bytes ? bytes(request.received_bytes) : ""}
          </span>
          <span class="w-14 shrink-0 text-right text-dim">
            {request.ms === null ? "" : milliseconds(request.ms)}
          </span>
        </button>
        {#if expanded}
          <div {@attach reveal} class="grid gap-3 border-t border-line bg-raised/50 p-3">
            {#if sent}
              <p class="font-mono wrap-anywhere text-ink">
                {sent.method}
                {sent.host}{sent.url}
              </p>
            {:else}
              <p class="text-dim">Request method and URL unavailable</p>
            {/if}
            <div class={["grid gap-3", sent?.bytes && "grid-cols-2"]}>
              {#if sent?.bytes}
                <section aria-label="Request body" class="min-w-0">
                  <header class="flex h-6 items-center gap-2">
                    <h4 class="font-medium text-ink">Request</h4>
                    <span class="text-dim">{bytes(sent.bytes)}</span>
                  </header>
                  {@render body(
                    request.sent_preview ? (bodies?.sent ?? null) : "",
                    sent.bytes,
                    null,
                    sent.omitted,
                  )}
                </section>
              {/if}
              <section aria-label="Response body" class="min-w-0">
                <header class="flex h-6 items-center gap-2">
                  <h4 class="font-medium text-ink">Response</h4>
                  <span class={color}>{request.status}</span>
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
          </div>
        {/if}
      </li>
    {/each}
    {#if cut}
      <li class="border-t border-line">
        <button
          type="button"
          onclick={() => onpage({ first: 0, limit: portion, errorsOnly: false })}
          disabled={loading}
          class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
        >
          {loading ? "Loading" : "Show all"}
          {count(total)}
        </button>
      </li>
    {:else if rest > 0}
      <li class="border-t border-line">
        <button
          type="button"
          onclick={() => onpage({ ...page, limit: page.limit + portion })}
          disabled={loading}
          class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
        >
          Show {count(Math.min(portion, rest))} more of {count(page.errorsOnly ? errors : total)}
        </button>
      </li>
    {/if}
  </ol>
</section>
