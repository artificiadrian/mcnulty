<script lang="ts">
  import { askRequest, paths } from "../../api/client";
  import { bytes, count, milliseconds, offset } from "../../ui/format";
  import type { Request } from "../../api/schema";
  import { isServerError, loudness, pickRequests } from "../timeline";
  import Value from "../../ui/Value.svelte";
  import LongText from "./LongText.svelte";

  /** A turn's web requests. `address` is the turn's, below which each request's bodies load when opened. */
  let {
    requests,
    start,
    address,
    revision,
  }: { requests: Request[]; start: number; address: string; revision: string } = $props();

  const portion = 100;
  /** Rows shown before the reader asks for all, so one turn's scan does not bury the next turn. */
  const preview = 5;
  const barHeight = 28;
  /** What a row shows for a request that came before the traffic recorder was ready. */
  const unrecorded = { method: "?", host: "", url: "(request not recorded)", bytes: 0 };

  let errorsOnly = $state(false);
  let limit = $state(portion);
  let open = $state<number | null>(null);
  let full = $state(false);
  let width = $state(0);

  const errors = $derived(requests.filter((request) => request.status >= 400).length);
  /** Requests by the first digit of their status, for the header. */
  const classes = $derived.by(() => {
    const counts: Record<string, number> = {};
    for (const { status } of requests) {
      const name = `${Math.floor(status / 100)}xx`;
      counts[name] = (counts[name] ?? 0) + 1;
    }
    return Object.entries(counts).sort(([a], [b]) => a.localeCompare(b));
  });

  let bodies = $state.raw<{ index: number; sent: string; received: string } | null>(null);
  let missing = $state<number | null>(null);

  $effect(() => {
    const index = open;
    if (index === null || bodies?.index === index) return;
    let gone = false;
    askRequest(fetch, paths.detail(address, revision, index)).then(
      (data) => {
        if (!gone) bodies = { index, ...data };
      },
      () => {
        if (!gone) missing = index;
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

  function splitUrl(url: string) {
    const at = url.indexOf("?");
    return at < 0 ? { path: url, query: "" } : { path: url.slice(0, at), query: url.slice(at) };
  }
  const cut = $derived(!full && requests.length > preview);
  const picked = $derived(pickRequests(requests, errorsOnly, cut ? preview : limit));
  const slowest = $derived(Math.max(1, ...requests.map((request) => request.ms ?? 0)));
  const hosts = $derived(new Set(requests.map((request) => request.sent?.host ?? "")).size);
  const pitch = $derived(Math.min(10, width / requests.length));

  const bars = $derived.by(() => {
    const paths = { calm: "", refused: "", failed: "" };
    requests.forEach(({ ms, status }, index) => {
      const height = Math.max(2, loudness(ms ?? 0, slowest) * barHeight);
      const bar = pitch > 3 ? pitch - 1.5 : pitch * 0.75;
      const kind = isServerError(status) ? "failed" : status >= 400 ? "refused" : "calm";
      paths[kind] +=
        `M${(index * pitch).toFixed(2)} ${(barHeight - height).toFixed(1)}h${bar.toFixed(2)}V${barHeight}h-${bar.toFixed(2)}z`;
    });
    return paths;
  });

  function statusColor(status: number) {
    if (isServerError(status)) return "text-trouble";
    return status >= 400 ? "text-ink" : "text-dim";
  }

  function show(event: MouseEvent & { currentTarget: SVGSVGElement }) {
    const index = Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left) / pitch);
    if (!requests[index]) return;
    errorsOnly = false;
    limit = Math.max(limit, index + 10);
    open = index;
  }

  const tab = "h-6 rounded-sm px-2";

  /** Bring a request that was opened from the bars into view. */
  function reveal(element: HTMLElement) {
    element.scrollIntoView({ block: "nearest" });
  }
</script>

{#snippet body(text: string | null, total: number, type: string | null)}
  {#if !total}
    <!-- The header already says "no body". -->
  {:else if text === null}
    <p class="text-dim">{missing === open ? "Not found" : "Loading"}</p>
  {:else if !text}
    <p class="text-dim" title="Binary, or after the first 2,000 requests of the run">Not recorded</p>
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
    <span class="text-dim">{count(requests.length)}</span>
    <span class="text-faint" title="Assigned to turns by time">Approximate turn</span>
    {#each classes as [name, times] (name)}
      <span class="ml-2 text-faint">{name}</span>
      <span class={name === "5xx" ? "text-trouble" : "text-text"}>{count(times)}</span>
    {/each}
    {#if !cut && errors && errors < requests.length}
      <button
        type="button"
        aria-pressed={errorsOnly}
        onclick={() => (errorsOnly = !errorsOnly)}
        class={[
          tab,
          "ml-auto",
          errorsOnly ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
        ]}
      >
        Errors only <span class={errorsOnly ? "text-accent" : "text-text"}>{count(errors)}</span>
      </button>
    {/if}
  </header>

  {#if !cut && requests.length >= 12}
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
            <rect x={open * pitch - 1} width={pitch} height={barHeight} class="fill-accent/40" />
          {/if}
        </svg>
      </div>
      <span class="w-24 shrink-0">Response time, up to {milliseconds(slowest)}</span>
    </div>
  {/if}

  <ol class="overflow-hidden rounded-md border border-line bg-page text-xs">
    {#each picked.shown as request (request.index)}
      {@const expanded = open === request.index}
      {@const sent = request.sent ?? unrecorded}
      {@const { path, query } = splitUrl(sent.url)}
      <li class="border-line not-first:border-t">
        <button
          type="button"
          aria-expanded={expanded}
          onclick={() => (open = expanded ? null : request.index)}
          class={[
            "flex h-7 w-full items-center gap-3 px-3 text-left -outline-offset-2 hover:bg-hover",
            expanded && "bg-raised",
          ]}
        >
          <span class="w-12 shrink-0 text-right text-dim"><Value text={offset(request.time - start)} /></span>
          <span class={["w-8 shrink-0 font-medium", statusColor(request.status)]}>
            {request.status}
          </span>
          <span class="w-12 shrink-0 font-mono text-dim">{sent.method}</span>
          <span class="min-w-0 flex-1 truncate font-mono text-text">
            {#if hosts > 1}<span class="text-dim">{sent.host}</span>{/if}{path}<span class="text-faint">
              {query}
            </span>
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
            <p class="font-mono wrap-anywhere text-ink">
              {sent.method}
              {sent.host}{sent.url}
            </p>
            <div class={["grid gap-3", sent.bytes > 0 && "grid-cols-2"]}>
              {#if sent.bytes}
                <section aria-label="Request body" class="min-w-0">
                  <header class="flex h-6 items-center gap-2">
                    <h4 class="font-medium text-ink">Request</h4>
                    <span class="text-dim">{bytes(sent.bytes)}</span>
                  </header>
                  {@render body(bodies?.index === request.index ? bodies.sent : null, sent.bytes, null)}
                </section>
              {/if}
              <section aria-label="Response body" class="min-w-0">
                <header class="flex h-6 items-center gap-2">
                  <h4 class="font-medium text-ink">Response</h4>
                  <span class={statusColor(request.status)}>{request.status}</span>
                  {#if request.type}<span class="truncate font-mono text-dim">{request.type}</span>{/if}
                  <span class="text-dim">
                    {request.received_bytes ? bytes(request.received_bytes) : "no body"}
                  </span>
                </header>
                {@render body(
                  bodies?.index === request.index ? bodies.received : null,
                  request.received_bytes,
                  request.type,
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
          onclick={() => (full = true)}
          class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
        >
          Show all {count(requests.length)}
        </button>
      </li>
    {:else if picked.total > picked.shown.length}
      <li class="border-t border-line">
        <button
          type="button"
          onclick={() => (limit += portion)}
          class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
        >
          Show {count(Math.min(portion, picked.total - picked.shown.length))} more of {count(picked.total)}
        </button>
      </li>
    {/if}
  </ol>
</section>
