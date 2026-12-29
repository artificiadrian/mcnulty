<script lang="ts">
  import type { Latest } from "#lib/api/latest.svelte.ts";
  import type { TurnGroups } from "#lib/api/schema.ts";
  import type { Found } from "#lib/run/found.ts";
  import { ListPlace } from "#lib/run/turn/list-place.svelte.ts";
  import ListSwitch from "#lib/run/turn/ListSwitch.svelte";
  import PartHeading from "#lib/run/turn/PartHeading.svelte";
  import { count } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import CallbackGroups from "./CallbackGroups.svelte";
  import CallbackList from "./CallbackList.svelte";

  /** What the target sent to the agent during a turn: equal callbacks on one row, or each in order of time. */
  let {
    groups,
    total,
    start,
    address,
    revision,
    found: given,
  }: {
    groups: Latest<TurnGroups>;
    /** How many callbacks the turn has. */
    total: number;
    /** When the turn started. */
    start: number;
    /** The turn's address, below which its callbacks load. */
    address: string;
    revision: string;
    /** What a search found among them. The list opens there. */
    found?: Found;
  } = $props();

  // A live run passes the same place again and again. Only a new one may move the reader.
  const found = $derived(given);
  let grouped = $derived(!found);
  const place = $derived(new ListPlace(found?.id));
</script>

<section aria-label="Callbacks">
  <PartHeading title="Callbacks" over="list" hint="Approximate turn, assigned by time">
    <span class="text-dim">{count(total)}</span>
    <div class="ml-auto"><ListSwitch bind:grouped /></div>
  </PartHeading>
  <Frame>
    {#if grouped}
      <CallbackGroups
        groups={groups.data?.callbacks ?? []}
        {start}
        {address}
        revision={groups.version ?? revision}
        loading={groups.loading}
        failed={groups.failed}
        onretry={groups.retry}
      />
    {:else}
      <CallbackList {start} {address} {revision} {place} {found} />
    {/if}
  </Frame>
</section>
