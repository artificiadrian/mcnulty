<script lang="ts">
  import { askManyAnswers, partRows, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { ManyAnswers } from "#lib/api/schema.ts";
  import OpenedPart from "#lib/run/turn/OpenedPart.svelte";
  import PagedList from "#lib/ui/PagedList.svelte";
  import { asOfCount } from "#lib/run/turn/revision.svelte.ts";
  import type { OpenedGroups } from "./opened.svelte";
  import OpenedGroup from "./OpenedGroup.svelte";
  import RequestGroupRow from "./RequestGroupRow.svelte";

  /** The groups inside an opened row with many different answers. */
  let {
    many,
    opened,
    start,
    address,
    revision,
  }: { many: ManyAnswers; opened: OpenedGroups; start: number; address: string; revision: string } = $props();

  let first = $state(0);
  const known = asOfCount(() => ({ count: many.count, revision }));
  const page = new Latest(askManyAnswers, () => ({
    subject: String(first),
    version: known.revision,
    url: paths.part(address, known.revision, `/many/${many.id}`, { first }),
  }));
</script>

<OpenedPart>
  <PagedList
    {first}
    shown={page.data?.groups.length ?? 0}
    total={page.data?.total ?? 0}
    size={partRows}
    loading={page.loading}
    failed={page.failed}
    onretry={page.retry}
    onpage={(next: number) => (first = next)}
  >
    {#each page.data?.groups as group (group.id)}
      <RequestGroupRow
        row={group}
        host={false}
        {start}
        open={opened.has(group)}
        onclick={() => opened.toggle(group)}
      >
        <OpenedGroup {group} {start} {address} revision={page.version ?? revision} />
      </RequestGroupRow>
    {/each}
  </PagedList>
</OpenedPart>
