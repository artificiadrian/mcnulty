<script lang="ts">
  import { untrack } from "svelte";
  import { askGroup, partRows, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { Request, RequestGroup } from "#lib/api/schema.ts";
  import OpenedPart from "#lib/run/turn/OpenedPart.svelte";
  import { asOfCount } from "#lib/run/turn/revision.svelte.ts";
  import PagedList from "#lib/ui/PagedList.svelte";
  import OpenedRequest from "./OpenedRequest.svelte";
  import RequestRow from "./RequestRow.svelte";

  /** An opened group: its samples with saved bodies, then all of its requests. A single request shows at once. */
  let {
    group,
    start,
    address,
    revision,
  }: { group: RequestGroup; start: number; address: string; revision: string } = $props();

  type List = "samples" | "all";

  let first = $state(0);
  /** A sample is in both lists, and only the row that the reader chose opens. */
  let picked = $state.raw<{ list: List; id: number } | null>();
  const known = asOfCount(() => ({ count: group.count, revision }));
  const page = new Latest(askGroup, () => ({
    subject: String(first),
    version: known.revision,
    url: paths.part(address, known.revision, `/groups/${group.id}`, { first }),
  }));

  const total = $derived(page.data?.total ?? 0);
  /** With few requests, the samples are all there is. */
  const samples = $derived(page.data && page.data.samples.length < total ? page.data.samples : []);
  /** A group that had one request when it was opened keeps showing it when more come. */
  const alone = untrack(() => group.count === 1);
  const single = $derived(alone && !first ? page.data?.requests[0]?.id : undefined);
  const open = $derived(
    picked !== undefined ? picked : single === undefined ? null : { list: "all" as const, id: single },
  );

  function toggle(list: List, id: number) {
    picked = open?.list === list && open.id === id ? null : { list, id };
  }

  /** Opens the sample at a position of the turn. */
  function pick(index: number) {
    const sample = page.data?.samples.find((request) => request.index === index);
    if (sample) picked = { list: samples.length ? "samples" : "all", id: sample.id };
  }
</script>

{#snippet rows(requests: Request[], list: List)}
  {#each requests as request (request.id)}
    <RequestRow
      {request}
      {start}
      host={false}
      open={open?.list === list && open.id === request.id}
      alone={total === 1}
      onclick={() => toggle(list, request.id)}
    >
      <OpenedRequest {request} {address} revision={page.version ?? revision} onpick={pick} />
    </RequestRow>
  {/each}
{/snippet}

<OpenedPart>
  {#if samples.length}
    <h4 class="px-3 py-1 text-xs/5 text-ink">Samples</h4>
    <ol class="border-y border-line text-xs">{@render rows(samples, "samples")}</ol>
    <h4 class="px-3 py-1 text-xs/5 text-ink">All requests</h4>
  {/if}
  <div class={[samples.length && "border-t border-line"]}>
    <PagedList
      {first}
      shown={page.data?.requests.length ?? 0}
      {total}
      size={partRows}
      loading={page.loading}
      failed={page.failed}
      onretry={page.retry}
      onpage={(next: number) => (first = next)}
    >
      {@render rows(page.data?.requests ?? [], "all")}
    </PagedList>
  </div>
</OpenedPart>
