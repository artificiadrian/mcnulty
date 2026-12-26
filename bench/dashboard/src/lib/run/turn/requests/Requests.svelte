<script lang="ts">
  import { previewRows, type RequestPage } from "#lib/api/client.ts";
  import type { Request, RequestBars, StatusCounts } from "#lib/api/schema.ts";
  import PartHeading from "#lib/run/turn/PartHeading.svelte";
  import { countRequests } from "#lib/run/turns.ts";
  import { count } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import Toggle from "#lib/ui/Toggle.svelte";
  import OpenedRequest from "./OpenedRequest.svelte";
  import RequestRow from "./RequestRow.svelte";
  import { identify } from "./requests";
  import ResponseTimes from "./ResponseTimes.svelte";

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
  const whole: RequestPage = { first: 0, limit: portion, errorsOnly: false };

  /** While a run is live, a late request can shift the others. The row tells whether an index still means the same one. */
  let selection = $state.raw<{ index: number; row: string | null } | null>(null);
  const opened = $derived.by(() => {
    const row = requests.find((request) => request.index === selection?.index);
    return row && (selection?.row === null || selection?.row === identify(row)) ? row : null;
  });
  const open = $derived(opened?.index ?? null);

  function select(index: number) {
    const row = requests.find((request) => request.index === index);
    selection = open === index ? null : { index, row: row ? identify(row) : null };
  }

  /** Opens a request that may be on another page. */
  function pick(index: number) {
    if (page.errorsOnly || index < page.first || index >= page.first + page.limit)
      onpage({ ...whole, first: index < portion ? 0 : index });
    select(index);
  }

  const total = $derived(countRequests(statuses));
  const errors = $derived(countRequests(statuses, 4));
  const cut = $derived(page.limit === previewRows && total > page.limit);
  const rest = $derived((page.errorsOnly ? errors : total - page.first) - requests.length);
  const hosts = $derived(new Set(requests.flatMap(({ sent }) => (sent ? [sent.host] : []))).size);
</script>

{#snippet turnTo(next: RequestPage, label: string)}
  <li class="border-line not-first:border-t">
    <button
      type="button"
      onclick={() => onpage(next)}
      disabled={loading}
      class="h-7 w-full px-3 text-left text-accent -outline-offset-2 hover:bg-hover"
    >
      {label}
    </button>
  </li>
{/snippet}

<section aria-label="Requests">
  <PartHeading title="Requests" over="list">
    <span class="text-dim">{count(total)}</span>
    <span class="text-dim" title="Assigned to turns by time">Approximate turn</span>
    {#each Object.entries(statuses) as [name, times] (name)}
      <span class="ml-2 text-dim">{name}</span>
      <span class={name === "5xx" ? "text-trouble" : "text-text"}>{count(times)}</span>
    {/each}
    {#if !cut && errors && errors < total}
      <div class="ml-auto">
        <Toggle
          pressed={page.errorsOnly}
          disabled={loading}
          onclick={() => onpage({ ...whole, errorsOnly: !page.errorsOnly })}
        >
          Errors only <span class={page.errorsOnly ? "text-accent" : "text-text"}>{count(errors)}</span>
        </Toggle>
      </div>
    {/if}
  </PartHeading>

  {#if !cut && total >= 12}<ResponseTimes {chart} {open} onpick={pick} />{/if}

  <Frame>
    <ol class="text-xs">
      {#if page.first}
        {@render turnTo(whole, "Back to the first request")}
      {/if}
      {#each requests as request (request.index)}
        <RequestRow {request} {start} host={hosts > 1} open={open === request.index} onselect={select}>
          <OpenedRequest {request} {address} {revision} />
        </RequestRow>
      {/each}
      {#if cut}
        {@render turnTo(whole, `${loading ? "Loading" : "Show all"} ${count(total)}`)}
      {:else if rest > 0}
        {@render turnTo(
          { ...page, limit: page.limit + portion },
          `Show ${count(Math.min(portion, rest))} more of ${count(page.errorsOnly ? errors : total)}`,
        )}
      {/if}
    </ol>
  </Frame>
</section>
