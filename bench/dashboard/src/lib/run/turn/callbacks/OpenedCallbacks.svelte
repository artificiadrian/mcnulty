<script lang="ts">
  import { untrack } from "svelte";
  import { askCallbackGroup, partRows, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { CallbackGroup } from "#lib/api/schema.ts";
  import OpenedPart from "#lib/run/turn/OpenedPart.svelte";
  import { asOfCount } from "#lib/run/turn/revision.svelte.ts";
  import PagedList from "#lib/ui/PagedList.svelte";
  import CallbackRow from "./CallbackRow.svelte";

  /** The callbacks of an opened group. A single one shows at once. */
  let {
    group,
    start,
    address,
    revision,
  }: { group: CallbackGroup; start: number; address: string; revision: string } = $props();

  let first = $state(0);
  // A group that had one callback when it was opened keeps showing it when more come.
  let picked = $state(untrack(() => (group.count === 1 ? group.id : null)));
  const known = asOfCount(() => ({ count: group.count, revision }));
  const page = new Latest(askCallbackGroup, () => ({
    subject: String(first),
    version: known.revision,
    url: paths.part(address, known.revision, `/callbacks/${group.id}`, { first }),
  }));
  const total = $derived(page.data?.total ?? 0);
</script>

<OpenedPart>
  <PagedList
    {first}
    shown={page.data?.callbacks.length ?? 0}
    {total}
    size={partRows}
    loading={page.loading}
    failed={page.failed}
    onretry={page.retry}
    onpage={(next: number) => (first = next)}
  >
    {#each page.data?.callbacks as callback (callback.id)}
      <!-- Only some keep their body, and all of a group have the same one. -->
      <CallbackRow
        callback={callback.body ? callback : { ...callback, body: group.body }}
        {start}
        host={false}
        open={picked === callback.id}
        alone={total === 1}
        onclick={() => (picked = picked === callback.id ? null : callback.id)}
      />
    {/each}
  </PagedList>
</OpenedPart>
