<script lang="ts">
  import { askRequests, partRows, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { Found } from "#lib/run/found.ts";
  import type { ListPlace } from "#lib/run/turn/list-place.svelte.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import PagedList from "#lib/ui/PagedList.svelte";
  import OpenedRequest from "./OpenedRequest.svelte";
  import RequestRow from "./RequestRow.svelte";
  import ResponseTimes from "./ResponseTimes.svelte";

  /** A turn's requests in order of time, a part of them at once. */
  let {
    start,
    address,
    revision,
    place,
    errorsOnly,
    onall,
    found,
  }: {
    /** When the turn started. */
    start: number;
    /** The turn's address, below which the list and each request's bodies load. */
    address: string;
    revision: string;
    place: ListPlace;
    errorsOnly: boolean;
    /** Turns the filter off, for a request that it leaves out. */
    onall: () => void;
    /** What a search found here. */
    found?: Found;
  } = $props();

  const list = new Latest(askRequests, () => ({
    subject: JSON.stringify([place.part, errorsOnly]),
    version: revision,
    url: paths.part(address, revision, "/requests", place.part, errorsOnly),
  }));

  const requests = $derived(list.data?.requests ?? []);
  const open = $derived(requests.find((request) => place.isOpen(request.id, request.index)));
  const hosts = $derived(new Set(requests.flatMap(({ sent }) => (sent ? [sent.host] : []))).size);

  function pick(index: number) {
    onall();
    place.pick(index);
  }
</script>

{#if list.data && list.data.chart.size * list.data.chart.bars.length >= 12}
  <ResponseTimes chart={list.data.chart} open={open?.index ?? null} onpick={pick} />
{/if}
<Frame>
  <PagedList
    first={list.data?.first ?? 0}
    shown={requests.length}
    total={list.data?.total ?? 0}
    size={partRows}
    loading={list.loading}
    failed={list.failed}
    onretry={list.retry}
    onpage={(first: number) => (place.part = { first })}
  >
    {#each requests as request (request.id)}
      <RequestRow
        {request}
        {start}
        host={hosts > 1}
        open={request === open}
        onclick={() => place.toggle(request.id, request.index)}
      >
        <OpenedRequest
          {request}
          {address}
          revision={list.version ?? revision}
          onpick={pick}
          found={request.id === found?.id ? found : undefined}
        />
      </RequestRow>
    {/each}
  </PagedList>
</Frame>
