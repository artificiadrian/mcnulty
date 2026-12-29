<script lang="ts">
  import { askRun } from "#lib/api/client.ts";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import { panels, type Show } from "#lib/navigation/view.ts";
  import { unfinished as isUnfinished } from "#lib/outcome/status.ts";
  import { splitTask } from "#lib/outcome/task.ts";
  import Details from "#lib/run/details/Details.svelte";
  import Gaps from "#lib/run/gaps/Gaps.svelte";
  import Header from "#lib/run/header/Header.svelte";
  import Landmarks from "#lib/run/Landmarks.svelte";
  import Output from "#lib/run/output/Output.svelte";
  import { Place } from "#lib/run/place.svelte.ts";
  import Search from "#lib/run/search/Search.svelte";
  import Timeline from "#lib/run/timeline/Timeline.svelte";
  import Transcript from "#lib/run/transcript/Transcript.svelte";
  import TurnList from "#lib/run/turn-list/TurnList.svelte";
  import { foldRepeats } from "#lib/run/turns.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import Notice from "#lib/ui/Notice.svelte";
  import Tab from "#lib/ui/Tab.svelte";
  import type { PageProps } from "./$types";

  let { data, params }: PageProps = $props();

  const run = $derived(data.run);
  const live = $derived(run.status === "running");
  const unfinished = $derived(isUnfinished(run));
  const clock = new Clock(() => live);
  poll(
    () => data.address,
    () => (unfinished ? 1000 : askRun.stale(data.address) ? 2000 : 15_000),
  );

  const turns = $derived(run.timeline);
  const groups = $derived(foldRepeats(turns));
  const start = $derived(run.started ?? turns[0]?.asked ?? 0);
  const total = $derived(live ? Math.max(0, clock.now - start) / 1000 : run.seconds);
  const place = new Place({
    get run() {
      return run;
    },
    get key() {
      return data.address;
    },
    get unfinished() {
      return unfinished;
    },
  });
  let resultCut = $state(false);
  const section = $derived(here.view.panel ?? (!turns.length && !unfinished ? "output" : "transcript"));
</script>

<svelte:head>
  <title>{splitTask(run.task).name}, attempt {run.attempt}, McNulty Bench</title>
</svelte:head>

<!-- Another run starts with fresh lists, at their own scroll positions. -->
{#key data.address}
  <main class="flex min-h-0 flex-1 flex-col">
    <Header
      {run}
      {total}
      {unfinished}
      outputShown={section === "output"}
      onjump={place.jump}
      bind:resultCut
    />

    <div class="flex h-10 shrink-0 items-center justify-between gap-5 border-b border-line px-6">
      <div role="group" aria-label="Run sections" class="flex h-full shrink-0 gap-5">
        {#each panels as item (item)}
          <Tab selected={section === item} onclick={() => void setView({ panel: item })}>
            {item[0]?.toUpperCase()}{item.slice(1)}
          </Tab>
        {/each}
      </div>
      <Landmarks {run} onjump={place.jump} />
    </div>
    {#if run.problem}
      <p role="status" class="border-b border-line px-6 py-2 text-xs text-trouble">
        Timeline {run.problem}
      </p>
    {/if}
    {#if section === "output"}
      <Output {run} {resultCut} />
    {:else if section === "details"}
      <Details {run} />
    {:else if turns.length}
      <section aria-label="Timeline" class="shrink-0 border-b border-line bg-panel px-6 py-2">
        <Timeline {run} now={clock.now} selected={place.current} onselect={place.jump} />
      </section>

      <div class="flex min-h-0 flex-1">
        <section aria-label="Turns" class="flex min-h-0 w-80 shrink-0 flex-col border-r border-line xl:w-md">
          <Search address={data.address} turns={run.turns} onopen={place.open}>
            <TurnList
              {run}
              {groups}
              now={clock.now}
              current={place.current}
              following={place.following}
              folds={place.folds}
              show={here.view.show}
              onjump={place.jump}
              onfilter={(show: Show) => void setView({ show })}
              onfollow={place.follow}
            />
          </Search>
        </section>
        <section aria-label="Transcript" class="flex min-h-0 min-w-0 flex-1 flex-col">
          <Transcript
            bind:this={place.transcript}
            {run}
            {groups}
            name={params}
            now={clock.now}
            {live}
            {start}
            folds={place.folds}
            following={place.following}
            initial={place.current}
            onscrolled={place.scrolled}
            onread={() => place.follow(false)}
          />
        </section>
      </div>
    {:else if run.status === "running"}
      <Notice title="Starting" />
    {:else if run.status === "waiting"}
      <Notice title="Waiting for earlier runs" />
    {:else if run.started === null}
      <Notice title="No timeline" />
    {:else}
      <Notice title="Ended before the first turn" />
    {/if}
    {#if section === "transcript" && !turns.length && run.unplaced_gaps.length}
      <div class="border-t border-line px-6 py-2"><Gaps gaps={run.unplaced_gaps} /></div>
    {/if}
  </main>
{/key}
