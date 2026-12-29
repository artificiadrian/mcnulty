<script lang="ts">
  import { SvelteSet } from "svelte/reactivity";
  import { partRows } from "#lib/api/client.ts";
  import type { CallbackGroup } from "#lib/api/schema.ts";
  import GroupRow from "#lib/run/turn/GroupRow.svelte";
  import MessageAddress from "#lib/run/turn/MessageAddress.svelte";
  import PagedList from "#lib/ui/PagedList.svelte";
  import OpenedCallbacks from "./OpenedCallbacks.svelte";

  /** A turn's callbacks with one row for all with the same sender, method, path and body. */
  let {
    groups,
    start,
    address,
    revision,
    loading,
    failed,
    onretry,
  }: {
    groups: CallbackGroup[];
    /** When the turn started. */
    start: number;
    /** The turn's address, below which each group loads. */
    address: string;
    /** The turn's revision that `groups` are from. */
    revision: string;
    loading: boolean;
    failed: boolean;
    onretry: () => void;
  } = $props();

  let first = $state(0);
  const opened = new SvelteSet<number>();
  const shown = $derived(groups.slice(first, first + partRows));
  const hosts = $derived(new Set(groups.map(({ host }) => host)).size);

  function toggle(id: number) {
    if (!opened.delete(id)) opened.add(id);
  }
</script>

<PagedList
  {first}
  shown={shown.length}
  total={groups.length}
  size={partRows}
  {loading}
  {failed}
  {onretry}
  onpage={(next: number) => (first = next)}
>
  {#each shown as group (group.id)}
    <GroupRow
      times={group.count}
      sizes={group.bytes}
      sizeOf="Request body"
      first={group.first - start}
      open={opened.has(group.id)}
      onclick={() => toggle(group.id)}
    >
      {#snippet what()}
        <MessageAddress sent={{ ...group, url: group.url ?? group.path }} host={hosts > 1} followed />
        <span class="min-w-0 flex-1 truncate font-mono text-dim" title="Body">{group.body}</span>
        <span class="w-24 shrink-0 truncate text-right text-dim" title="Sender {group.sender}">
          {group.sender}
        </span>
      {/snippet}
      <OpenedCallbacks {group} {start} {address} {revision} />
    </GroupRow>
  {/each}
</PagedList>
