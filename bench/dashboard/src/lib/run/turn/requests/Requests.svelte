<script lang="ts">
  import type { Latest } from "#lib/api/latest.svelte.ts";
  import type { StatusCounts, TurnGroups } from "#lib/api/schema.ts";
  import type { Found } from "#lib/run/found.ts";
  import { ListPlace } from "#lib/run/turn/list-place.svelte.ts";
  import ListSwitch from "#lib/run/turn/ListSwitch.svelte";
  import PartHeading from "#lib/run/turn/PartHeading.svelte";
  import { countRequests } from "#lib/run/turns.ts";
  import { count } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import Toggle from "#lib/ui/Toggle.svelte";
  import RequestGroups from "./RequestGroups.svelte";
  import RequestList from "./RequestList.svelte";

  /** A turn's web requests: similar ones on one row, or each on its own in order of time. */
  let {
    groups,
    statuses,
    start,
    address,
    revision,
    found: given,
  }: {
    groups: Latest<TurnGroups>;
    statuses: StatusCounts;
    /** When the turn started. */
    start: number;
    /** The turn's address, below which its requests load. */
    address: string;
    revision: string;
    /** What a search found among them. The list opens there. */
    found?: Found;
  } = $props();

  // A live run passes the same place again and again. Only a new one may move the reader.
  const found = $derived(given);
  let grouped = $derived(!found);
  let errorsOnly = $derived.by(() => {
    void found;
    return false;
  });
  const place = $derived(new ListPlace(found?.id));

  const total = $derived(countRequests(statuses));
  const errors = $derived(countRequests(statuses, 4));

  function filter(only: boolean) {
    errorsOnly = only;
    place.part = { first: 0 };
  }
</script>

<section aria-label="Requests">
  <PartHeading title="Requests" over="list" hint="Approximate turn, assigned by time">
    <span class="text-dim">{count(total)}</span>
    {#each Object.entries(statuses) as [name, times] (name)}
      <span class="ml-2 text-dim">{name}</span>
      <span class={name === "5xx" ? "text-trouble" : "text-text"}>{count(times)}</span>
    {/each}
    <div class="ml-auto flex gap-2">
      {#if errorsOnly || (errors && errors < total)}
        <Toggle pressed={errorsOnly} onclick={() => filter(!errorsOnly)}>
          Errors only <span class={errorsOnly ? "text-accent" : "text-text"}>{count(errors)}</span>
        </Toggle>
      {/if}
      <ListSwitch bind:grouped />
    </div>
  </PartHeading>

  {#if grouped}
    <Frame>
      <RequestGroups
        rows={groups.data?.requests ?? []}
        {errorsOnly}
        {start}
        {address}
        revision={groups.version ?? revision}
        loading={groups.loading}
        failed={groups.failed}
        onretry={groups.retry}
      />
    </Frame>
  {:else}
    <RequestList
      {start}
      {address}
      {revision}
      {place}
      {errorsOnly}
      onall={() => (errorsOnly = false)}
      {found}
    />
  {/if}
</section>
