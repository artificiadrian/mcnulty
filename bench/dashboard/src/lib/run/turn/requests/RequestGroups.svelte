<script lang="ts">
  import { partRows } from "#lib/api/client.ts";
  import PagedList from "#lib/ui/PagedList.svelte";
  import { rareRows, rowKey, withErrors, type Row } from "./groups";
  import ManyGroups from "./ManyGroups.svelte";
  import { OpenedGroups } from "./opened.svelte";
  import OpenedGroup from "./OpenedGroup.svelte";
  import RequestGroupRow from "./RequestGroupRow.svelte";

  /** A turn's requests with one row for all that are alike, in the order in which each kind first appears. */
  let {
    rows,
    errorsOnly,
    start,
    address,
    revision,
    loading,
    failed,
    onretry,
  }: {
    rows: Row[];
    errorsOnly: boolean;
    /** When the turn started. */
    start: number;
    /** The turn's address, below which each group loads. */
    address: string;
    /** The turn's revision that `rows` are from. */
    revision: string;
    loading: boolean;
    failed: boolean;
    onretry: () => void;
  } = $props();

  let first = $derived.by(() => {
    void errorsOnly;
    return 0;
  });
  const opened = new OpenedGroups(() => rows);
  const rare = $derived(rareRows(rows));
  const listed = $derived(errorsOnly ? withErrors(rows) : rows);
  const shown = $derived(listed.slice(first, first + partRows));
  const hosts = $derived(new Set(rows.flatMap(({ host }) => host ?? [])).size);
</script>

<PagedList
  {first}
  shown={shown.length}
  total={listed.length}
  size={partRows}
  {loading}
  {failed}
  {onretry}
  onpage={(next: number) => (first = next)}
>
  {#each shown as row (rowKey(row))}
    <RequestGroupRow
      {row}
      rare={rare.has(rowKey(row))}
      host={hosts > 1}
      {start}
      open={opened.has(row)}
      onclick={() => opened.toggle(row)}
    >
      {#if row.kind === "group"}
        <OpenedGroup group={row} {start} {address} {revision} />
      {:else}
        <ManyGroups many={row} {opened} {start} {address} {revision} />
      {/if}
    </RequestGroupRow>
  {/each}
</PagedList>
