<script lang="ts">
  import { askCallbacks, partRows, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { Found } from "#lib/run/found.ts";
  import type { ListPlace } from "#lib/run/turn/list-place.svelte.ts";
  import PagedList from "#lib/ui/PagedList.svelte";
  import CallbackRow from "./CallbackRow.svelte";

  /** A turn's callbacks in order of time, a part of them at once. */
  let {
    start,
    address,
    revision,
    place,
    found,
  }: {
    /** When the turn started. */
    start: number;
    address: string;
    revision: string;
    place: ListPlace;
    /** What a search found here. */
    found?: Found;
  } = $props();

  const list = new Latest(askCallbacks, () => ({
    subject: JSON.stringify(place.part),
    version: revision,
    url: paths.part(address, revision, "/callbacks", place.part),
  }));
  const callbacks = $derived(list.data?.callbacks ?? []);
  const first = $derived(list.data?.first ?? 0);
  const hosts = $derived(new Set(callbacks.map(({ host }) => host)).size);
</script>

<PagedList
  {first}
  shown={callbacks.length}
  total={list.data?.total ?? 0}
  size={partRows}
  loading={list.loading}
  failed={list.failed}
  onretry={list.retry}
  onpage={(next: number) => (place.part = { first: next })}
>
  {#each callbacks as callback, index (callback.id)}
    <CallbackRow
      {callback}
      {start}
      host={hosts > 1}
      open={place.isOpen(callback.id, first + index)}
      onclick={() => place.toggle(callback.id, first + index)}
      onpick={place.pick}
      found={callback.id === found?.id ? found : undefined}
    />
  {/each}
</PagedList>
