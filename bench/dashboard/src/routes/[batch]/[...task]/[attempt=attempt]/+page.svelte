<script lang="ts">
  import { askRun } from "#lib/api/client.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import { compact, elapsed, plural } from "#lib/ui/format.ts";
  import { runCost } from "#lib/outcome/cost.ts";
  import { splitTask } from "#lib/outcome/task.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import Fact from "#lib/run/header/Fact.svelte";
  import Notice from "#lib/ui/Notice.svelte";
  import Details from "#lib/run/details/Details.svelte";
  import Output from "#lib/run/output/Output.svelte";
  import Timeline from "#lib/run/timeline/Timeline.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Transcript from "#lib/run/transcript/Transcript.svelte";
  import TurnList from "#lib/run/turn-list/TurnList.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import {
    endings,
    gradeNote,
    measured,
    refusals,
    resultText,
    statuses,
    submission,
  } from "#lib/outcome/status.ts";
  import { firstTurn, foldRepeats } from "#lib/run/turns.ts";
  import { loopLength } from "#lib/outcome/repeats.ts";
  import { panels, type Show } from "#lib/navigation/view.ts";
  import { beforeNavigate } from "$app/navigation";
  import { navigating } from "$app/state";
  import { onDestroy, untrack } from "svelte";
  import { SvelteSet } from "svelte/reactivity";
  import type { PageProps } from "./$types";

  let { data, params }: PageProps = $props();

  const run = $derived(data.run);
  const live = $derived(run.status === "running");
  const clock = new Clock(() => live);
  poll(
    () => data.address,
    () => (live || run.status === "waiting" ? 1000 : askRun.stale(data.address) ? 2000 : 15_000),
  );

  const turns = $derived(run.timeline);
  const groups = $derived(foldRepeats(turns));
  const start = $derived(run.started ?? turns[0]?.asked ?? 0);
  /** A run that runs or waits to run follows its newest turn until the reader scrolls away. */
  const following = $derived(live || run.status === "waiting" ? here.view.turn === null : null);
  const key = $derived(data.address);
  /** The first turns of the folded stretches that the reader opened, shared by the list and the transcript. */
  const folds = $derived.by(() => {
    void key;
    return new SvelteSet<number>();
  });
  /** The turn at the top of the transcript. Each run starts at the turn in the address, or where it opens. */
  let current = $derived.by(() => {
    void key;
    return untrack(() => (here.view.turn ? Math.min(here.view.turn, run.turns) : firstTurn(run)));
  });
  let transcript = $state<{ jump: (turn: number) => Promise<void> }>();

  const name = $derived(splitTask(run.task));
  const section = $derived(
    here.view.panel ?? (!turns.length && following === null ? "output" : "transcript"),
  );
  const last = $derived(turns.findLast((turn) => turn.failure));
  const reply = $derived(turns.findLast((turn) => turn.answered));
  const origin = $derived(run.observation?.turn);
  const refused = $derived(refusals(run));
  const loop = $derived(loopLength(run.longest_repeat) ? run.longest_repeat : null);
  /** What ended the run, unless its status already says enough. */
  const headline = $derived(
    run.ending &&
      run.status !== "pass" &&
      (run.status !== "error" || (run.ending !== "reply" && run.ending !== "stopped")) &&
      endings[run.ending],
  );
  const total = $derived(live ? Math.max(0, clock.now - start) / 1000 : run.seconds);

  function jump(number: number) {
    clearTimeout(timer);
    current = number;
    void transcript?.jump(number);
    void setView({ turn: number, panel: null });
  }

  let timer: ReturnType<typeof setTimeout> | undefined;

  beforeNavigate(() => clearTimeout(timer));
  onDestroy(() => clearTimeout(timer));

  /** The address follows the reader, a moment after the scrolling stops. */
  function scrolled(top: number, end: boolean) {
    clearTimeout(timer);
    current = top;
    if (following && end) return;
    const run = key;
    timer = setTimeout(() => {
      // The reader can still scroll while another page loads, and saving the turn would cancel that.
      if (!navigating.to && run === key && here.view.turn !== top) void setView({ turn: top });
    }, 300);
  }
</script>

<svelte:head><title>{name.name}, attempt {run.attempt}, McNulty Bench</title></svelte:head>

<!-- Another run starts with fresh lists, at their own scroll positions. -->
{#key data.address}
  <main class="flex min-h-0 flex-1 flex-col">
    <section aria-label="Result" class="flex shrink-0 items-center gap-x-4 border-b border-line px-6">
      <div class="min-w-0 flex-1 py-3">
        <h1 class="flex flex-wrap items-center gap-x-4 gap-y-1 text-lg/6 text-ink">
          <span class="min-w-0 truncate font-mono font-semibold" title={run.task}>
            {#if name.suite}<span class="font-normal text-dim">{name.suite}/</span>{/if}{name.name}
          </span>
          <span class="flex min-w-0 flex-wrap items-center gap-2 wrap-anywhere">
            <StatusMark status={run.status} quiet class="size-5" />
            <span class="font-semibold">{statuses[run.status].word}</span>
            {#if headline}
              <span class="text-text" title={headline.hint}>{headline.word}</span>
            {/if}
          </span>
        </h1>

        <div class="flex flex-wrap items-center gap-x-3 text-xs/5 text-dim">
          {#if gradeNote(run)}<span class="text-ink">{gradeNote(run)}</span>{/if}
          {#if submission(run)}<span class="text-text">{submission(run)}</span>{/if}
          {#if run.exit === "timeout"}
            <span class="text-text">Bench timeout</span>
          {:else if run.exit !== null}
            <span>Exit {run.exit}</span>
          {/if}
          {#if run.over_budget}<span class="text-ink">Over budget</span>{/if}
          {#if run.has_flag && live && run.turns && !run.observation}Flag not observed yet{/if}
        </div>
        {#if resultText(run)}
          <button
            type="button"
            disabled={section === "output"}
            class={[
              "flex w-full items-center gap-2 text-left text-xs/5 enabled:hover:underline",
              run.status === "error" ? statuses.error.color : "text-text",
            ]}
            onclick={() => void setView({ panel: "output" })}
          >
            <span class="truncate">{resultText(run)}</span>
            {#if section !== "output"}<span class="shrink-0 text-dim">View output →</span>{/if}
          </button>
        {/if}
      </div>
      <dl class="flex max-w-1/2 flex-wrap items-center gap-x-4 gap-y-2 py-3 xl:gap-x-6">
        <Fact label="Total time"><Value text={elapsed(total, following !== null)} /></Fact>
        <Fact label="Cost"><Value text={runCost(run)} /></Fact>
        <Fact label="Turns">{measured(run, run.turns)}</Fact>
        <Fact label="Tokens in" title={measured(run, run.input_tokens)}>
          <Value text={measured(run, run.input_tokens, compact)} />
        </Fact>
        <Fact label="Tokens out" title={measured(run, run.output_tokens)}>
          <Value text={measured(run, run.output_tokens, compact)} />
        </Fact>
        <Fact label="Requests">{measured(run, run.requests)}</Fact>
      </dl>
    </section>

    <div class="flex h-10 shrink-0 items-center gap-5 border-b border-line px-6">
      <div role="group" aria-label="Run sections" class="flex h-full shrink-0 gap-5">
        {#each panels as item (item)}
          <button
            type="button"
            aria-pressed={section === item}
            class={[
              "h-full border-b-2 text-sm",
              section === item ? "border-accent text-ink" : "border-transparent text-dim hover:text-ink",
            ]}
            onclick={() => void setView({ panel: item })}
          >
            {item[0]?.toUpperCase()}{item.slice(1)}
          </button>
        {/each}
      </div>
      <div class="ml-auto flex flex-wrap items-center justify-end gap-x-4 text-xs text-text">
        {#if refused}
          <button type="button" class="hover:underline" onclick={() => void setView({ panel: "details" })}>
            {plural(refused, "proxy refusal")}
          </button>
        {/if}
        {#if last}
          <button type="button" class="text-failed hover:underline" onclick={() => jump(last.number)}>
            {plural(run.model_errors, "model error")} · Last on turn {last.number}
          </button>
        {/if}
        {#if origin != null}
          <button type="button" class="flex items-center gap-1 hover:underline" onclick={() => jump(origin)}>
            <FlagMark /> Flag first observed · Turn {origin}
          </button>
        {:else if loop && !live}
          <button type="button" class="hover:underline" onclick={() => jump(loop.first)}>
            Repeated output · Turns {loop.first} to {loop.last}
          </button>
        {/if}
        {#if reply}
          <button type="button" class="hover:underline" onclick={() => jump(reply.number)}>
            Last model reply · Turn {reply.number}
          </button>
        {/if}
      </div>
    </div>
    {#if run.coverage.length}
      <p role="status" class="border-b border-line px-6 py-2 text-xs text-trouble">
        {run.coverage.join(" · ")}
      </p>
    {/if}
    {#if section === "output"}
      <Output {run} />
    {:else if section === "details"}
      <Details {run} />
    {:else if turns.length}
      <section aria-label="Timeline" class="shrink-0 border-b border-line bg-panel px-6 py-2">
        <Timeline {run} now={clock.now} selected={current} onselect={jump} />
      </section>

      <div class="flex min-h-0 flex-1">
        <section aria-label="Turns" class="flex min-h-0 w-md shrink-0 flex-col border-r border-line 2xl:w-xl">
          <TurnList
            {run}
            {groups}
            now={clock.now}
            {current}
            {following}
            {folds}
            show={here.view.show}
            onjump={jump}
            onfilter={(show: Show) => void setView({ show })}
            onfollow={(follow: boolean) => {
              // A place saved from scrolling just before must not turn following off again.
              clearTimeout(timer);
              void setView({ turn: follow ? null : current });
            }}
          />
        </section>
        <section aria-label="Transcript" class="flex min-h-0 min-w-0 flex-1 flex-col">
          <Transcript
            bind:this={transcript}
            {run}
            {groups}
            name={params}
            now={clock.now}
            {live}
            {start}
            {folds}
            {following}
            initial={current}
            onscrolled={scrolled}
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
  </main>
{/key}
