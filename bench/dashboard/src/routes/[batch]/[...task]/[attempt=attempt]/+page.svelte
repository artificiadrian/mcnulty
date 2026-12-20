<script lang="ts">
  import { askRun } from "#lib/api/client.ts";
  import { Clock } from "#lib/ui/clock.svelte.ts";
  import { cause, compact, count, duration, money, splitTask } from "#lib/ui/format.ts";
  import { here, setView } from "#lib/navigation/here.svelte.ts";
  import AnswerMark from "#lib/ui/AnswerMark.svelte";
  import Fact from "#lib/ui/Fact.svelte";
  import Notice from "#lib/ui/Notice.svelte";
  import RunTimeline from "#lib/run/RunTimeline.svelte";
  import StatusMark from "#lib/ui/StatusMark.svelte";
  import Transcript from "#lib/run/transcript/Transcript.svelte";
  import TargetDown from "#lib/ui/TargetDown.svelte";
  import TurnList from "#lib/run/TurnList.svelte";
  import Value from "#lib/ui/Value.svelte";
  import { poll } from "#lib/api/poll.svelte.ts";
  import { endings, gradeNote, statuses, submission } from "#lib/ui/status.ts";
  import { elapsed, firstTurn, foldRepeats, loopLength, outages } from "#lib/run/timeline.ts";
  import type { Show } from "#lib/navigation/view.ts";
  import { beforeNavigate } from "$app/navigation";
  import { untrack } from "svelte";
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
  function measured(value: number, format = count) {
    if (run.started === null && !value) return "Unknown";
    return format(value);
  }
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
    return untrack(() => here.view.turn ?? firstTurn(run));
  });
  let transcript = $state<{ jump: (turn: number) => Promise<void> }>();

  const name = $derived(splitTask(run.task));
  const down = $derived(outages(run));
  const loop = $derived(loopLength(run.longest_repeat) ? run.longest_repeat : null);
  /** How an unsolved run ended. Flag suites fail only without the flag, so their detail adds nothing. */
  const headline = $derived.by(() => {
    if (run.status === "pass") return "";
    const ending = run.ending && endings[run.ending].sentence;
    const detail = run.detail && (!run.has_flag || run.status === "error") ? cause(run.detail) : "";
    return [ending, detail].filter(Boolean).join(". ");
  });
  const sources = { answer: "answer.txt", proxy: "proxy log", output: "other output" };
  const seen = $derived(run.observation);
  const discovered = $derived(elapsed(run.harness_started, seen?.time ?? null));
  const harness = $derived(elapsed(run.harness_started, run.harness_ended));
  const total = $derived(live ? Math.max(0, clock.now - start) / 1000 : run.seconds);

  function jump(number: number) {
    clearTimeout(timer);
    current = number;
    void transcript?.jump(number);
    void setView({ turn: number });
  }

  let timer: ReturnType<typeof setTimeout> | undefined;

  beforeNavigate(() => clearTimeout(timer));

  /** The address follows the reader, a moment after the scrolling stops. */
  function scrolled(top: number, end: boolean) {
    clearTimeout(timer);
    current = top;
    if (following && end) return;
    const run = key;
    timer = setTimeout(() => {
      if (run === key && here.view.turn !== top) void setView({ turn: top });
    }, 300);
  }
</script>

<svelte:head><title>{name.name}, attempt {run.attempt}, McNulty Bench</title></svelte:head>

<!-- Another run starts with fresh lists, at their own scroll positions. -->
{#key data.address}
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
            <span class="text-text" title={(run.ending && endings[run.ending].hint) || undefined}>
              {headline}
            </span>
          {/if}
        </span>
      </h1>
      <p class="flex min-h-5 flex-wrap items-center gap-x-3 text-xs/5 text-dim">
        {#if gradeNote(run)}<span class="text-ink">{gradeNote(run)}</span>{/if}
        {#if submission(run)}<span class="text-text">{submission(run)}</span>{/if}
        {#if run.match_source}
          <span title="First match in grading order">Grader match · {sources[run.match_source]}</span>
        {/if}
        {#if seen}
          {@const origin = seen.turn}
          <span class="flex flex-wrap items-center gap-x-1">
            <AnswerMark />Flag first observed{seen.source ? ` in ${seen.source}` : ""}
            {#if discovered !== null}<Value text={duration(discovered)} /> after harness start{:else}· Time
              unknown{/if}
            {#if run.harness_ended !== null && seen.time > run.harness_ended}
              (after exit){/if}
            · <Value text={money(seen.uncertain ? null : seen.spent, seen.spent ?? 0)} />
          </span>
          {#if origin !== null}
            <button
              type="button"
              class="text-text underline decoration-edge underline-offset-2 hover:text-ink hover:decoration-accent"
              onclick={() => jump(origin)}
            >
              Turn {origin} of {run.turns}
            </button>
          {/if}
        {:else if loop && !live}
          <button
            type="button"
            class="text-text underline decoration-edge underline-offset-2 hover:text-ink hover:decoration-accent"
            onclick={() => jump(loop.first)}
          >
            Turns {loop.first} to {loop.last}
          </button>
          <span>repeated earlier output</span>
        {:else if run.has_flag && live && run.turns}
          Flag not observed yet
        {/if}
      </p>
      {#if run.proxy}
        <p class="text-xs/5 text-dim">
          Proxy refusals · {count(run.proxy.capacity)} at capacity · {count(run.proxy.log_unavailable)} log unavailable
          · {count(run.proxy.budget)} budget exhausted
        </p>
      {:else if !live && run.status !== "waiting"}
        <p class="text-xs/5 text-dim">Proxy refusals unknown</p>
      {/if}
      {#if run.models.length || harness !== null || run.stop_reason || run.timed_out || run.exit_code !== null}
        <p class="flex min-w-0 flex-wrap items-center gap-x-3 text-xs/5 text-dim">
          {#if run.timed_out}
            <span class="text-text">Bench timeout</span>
          {:else if run.exit_code !== null}
            <span>Exit {run.exit_code}</span>
          {/if}
          {#if run.stop_reason}
            <span title="Self-reported stop reason">
              Harness reported · <span class="text-text">{run.stop_reason.replaceAll("_", " ")}</span>
            </span>
          {/if}
          {#if harness !== null}<span class="shrink-0">Harness <Value text={duration(harness)} /></span>{/if}
          {#if run.models.length}
            <span class="truncate" title={run.models.join(", ")}>{run.models.join(", ")}</span>
          {/if}
        </p>
      {/if}
    </div>
    <div class="flex max-w-1/2 items-stretch gap-4 self-stretch xl:gap-6">
      <dl class="flex flex-wrap items-center gap-x-4 gap-y-2 py-3 xl:gap-x-6">
        <Fact label="Total time"><Value text={duration(total)} /></Fact>
        <Fact label="Cost"><Value text={money(run.usd, run.spent)} /></Fact>
        <Fact label="Turns">{measured(run.turns)}</Fact>
        <Fact label="Tokens in"><Value text={measured(run.input_tokens, compact)} /></Fact>
        <Fact label="Tokens out"><Value text={measured(run.output_tokens, compact)} /></Fact>
      </dl>
      <dl
        class="flex flex-wrap items-center gap-x-4 gap-y-2 border-l border-line py-3 pl-4 xl:gap-x-6 xl:pl-6"
      >
        <Fact label="Requests">{measured(run.requests)}</Fact>
        <Fact label="4xx">{measured(run.client_errors)}</Fact>
        <Fact label="5xx">
          <span class={run.server_errors ? "text-trouble" : ""}>{measured(run.server_errors)}</span>
        </Fact>
        {#if down}
          <Fact label="Target down"><TargetDown times={down} /></Fact>
        {/if}
      </dl>
    </div>
  </section>

  {#if run.coverage.length}
    <p role="status" class="border-b border-line px-6 py-2 text-xs text-trouble">
      {run.coverage.join(" · ")}
    </p>
  {/if}
  {#if turns.length}
    <section aria-label="Timeline" class="shrink-0 border-b border-line bg-panel px-6 py-2">
      <RunTimeline {run} now={clock.now} selected={current} onselect={jump} />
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
{/key}
