<script lang="ts">
  import { clock, count, duration } from "#lib/ui/format.ts";
  import type { RunDetail, Turn } from "#lib/api/schema.ts";
  import { binRequests, coverage, ticks, turnAt } from "./scale";
  import { countRequests, groupSpan, seconds, serverErrors, turnSpans } from "#lib/run/turns.ts";
  import { findOutages } from "#lib/outcome/outages.ts";
  import { loopLength } from "#lib/outcome/repeats.ts";
  import { loudness } from "#lib/ui/chart.ts";
  import Value from "#lib/ui/Value.svelte";
  import Tip from "#lib/ui/Tip.svelte";

  /** The whole run on one time axis. A click selects the turn at that time. */
  let {
    run,
    now,
    selected,
    onselect,
  }: { run: RunDetail; now: number; selected: number | null; onselect: (turn: number) => void } = $props();

  // Each lane is a 16 pixel row, as tall as its label, and draws a 12 pixel bar in the middle.
  const lanes = { answer: 0, model: 16, code: 32, requests: 48, target: 64 };
  const row = 16;
  const bar = 12;
  const height = 80;
  const slice = 4;

  let width = $state(0);
  let pointer = $state.raw<{ turn: number; x: number; y: number } | null>(null);

  const span = $derived(coverage(run, now));
  const scale = $derived(width / (span.end - span.start));
  const marks = $derived(ticks(span, width / 110));
  const turns = $derived(run.timeline);
  // An open turn of a run that stopped has no end, so it lasts as long as the run.
  const until = $derived(run.harness_ended ?? (run.status === "running" ? now : span.end));
  function spanOf(turn: Turn) {
    return turnSpans(turn, run.status === "running" ? now : (turn.ended ?? until));
  }
  const spans = $derived(turns.map((turn) => ({ number: turn.number, ...spanOf(turn) })));
  const outages = $derived(findOutages(run.incidents, until));
  const bins = $derived(width ? binRequests(run.traffic, span, Math.ceil(width / slice)) : []);
  const busiest = $derived(Math.max(10, ...bins.map((bin) => bin.requests)));
  const answer = $derived(run.observation && run.observation.time >= span.start ? run.observation : null);
  const loop = $derived.by(() => {
    const stretch = loopLength(run.longest_repeat) ? run.longest_repeat : null;
    if (!stretch) return null;
    const group = turns.slice(stretch.first - 1, stretch.last);
    const bounds = groupSpan(group, run.status === "running" ? now : null);
    return bounds && { ...stretch, ...bounds };
  });
  const hovered = $derived(turns.find((turn) => turn.number === pointer?.turn));

  const at = (moment: number) => (moment - span.start) * scale;

  function block(start: number, end: number, top: number) {
    // Neighbours stay apart by one pixel as long as both can be seen.
    const size = Math.max(0.75, (end - start) * scale - 1);
    return `M${at(start).toFixed(2)} ${top + 2}h${size.toFixed(2)}v${bar}h-${size.toFixed(2)}z`;
  }

  const model = $derived(spans.map((turn) => block(turn.model.start, turn.model.end, lanes.model)).join(""));
  const code = $derived(
    spans
      .filter((turn) => turn.code.end > turn.code.start)
      .map((turn) => block(turn.code.start, turn.code.end, lanes.code))
      .join(""),
  );

  const requests = $derived.by(() => {
    const paths = { calm: "", failed: "" };
    const floor = lanes.requests + row - 2;
    bins.forEach((bin, index) => {
      if (!bin.requests) return;
      const size = Math.max(2, loudness(bin.requests, busiest) * bar);
      const bad = bin.failed ? Math.max(3, (size * bin.failed) / bin.requests) : 0;
      const left = index * slice;
      if (size > bad) paths.calm += `M${left} ${floor - size}h${slice - 1}v${size - bad}h-${slice - 1}z`;
      if (bad) paths.failed += `M${left} ${floor - bad}h${slice - 1}v${bad}h-${slice - 1}z`;
    });
    return paths;
  });

  function point(event: PointerEvent & { currentTarget: SVGSVGElement }) {
    const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
    const marker = event.target instanceof Element && event.target.closest("[data-observation]");
    const turn = marker ? answer?.turn : turnAt(turns, span.start + x / scale)?.number;
    pointer = turn ? { turn, x: event.clientX, y: event.clientY } : null;
  }
</script>

{#snippet band(number: number | null, color: string)}
  {@const turn = spans.find((other) => other.number === number)}
  {#if turn}
    <rect
      x={at(turn.model.start) - 1}
      width={Math.max(3, (turn.code.end - turn.model.start) * scale + 1)}
      {height}
      class={color}
    />
  {/if}
{/snippet}

<div class="flex gap-3 text-xs/4 text-dim">
  <div class="relative w-14 shrink-0" style:height="{height}px">
    <span class="absolute" style:top="{lanes.model}px">Model</span>
    <span class="absolute" style:top="{lanes.code}px">Code</span>
    <span class="absolute" style:top="{lanes.requests}px">Requests</span>
    <span class="absolute" style:top="{lanes.target}px">Target</span>
  </div>
  <div class="min-w-0 flex-1" bind:clientWidth={width}>
    <!-- The list of turns below offers the same choice as buttons, so this chart needs no keyboard way in. -->
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
    <svg
      {width}
      {height}
      class="block cursor-pointer overflow-visible"
      role="img"
      aria-label="Model time, code time, requests and target outages of {turns.length} turns"
      onpointermove={point}
      onpointerdown={point}
      onpointerleave={() => (pointer = null)}
      onclick={() => pointer && onselect(pointer.turn)}
    >
      <rect {width} {height} class="fill-transparent" />
      {#each marks as mark (mark)}
        <path d="M{mark * scale} {lanes.model}V{height}" class="stroke-line" />
      {/each}
      {#if loop}
        {@const left = at(loop.start)}
        <rect x={left} width={Math.max(3, at(loop.end) - left)} {height} class="fill-repeat/15" />
        <!-- The flag uses the same line. -->
        {#if !answer}
          <text
            x={left > width - 220 ? left - 6 : left + 6}
            y={lanes.answer + 12}
            text-anchor={left > width - 220 ? "end" : "start"}
            class="fill-ink text-xs"
          >
            Repeated output, turns {loop.first} to {loop.last}
          </text>
        {/if}
      {/if}
      {@render band(pointer?.turn ?? null, "fill-selected/70")}
      {@render band(selected, "fill-edge/80")}
      <path d={model} class="fill-accent/80" />
      <path d={code} class="fill-code" />
      <path d={requests.calm} class="fill-faint" />
      <path d={requests.failed} class="fill-trouble" />
      <path d="M0 {lanes.requests + row - 1.5}H{width}" class="stroke-edge" />
      <path d="M0 {lanes.target + row / 2}H{width}" class="stroke-line" stroke-width="2" />
      {#each outages as outage, index (index)}
        <rect
          x={at(outage.start)}
          y={lanes.target + 2}
          width={Math.max(3, (outage.end - outage.start) * scale)}
          height={bar}
          rx="1"
          class="fill-down"
        />
      {/each}
      {#if answer}
        {@const x = at(answer.time)}
        {@const left = x > width - 190}
        <g data-observation class:cursor-default={answer.turn === null}>
          <path d="M{x} {lanes.answer + 10}V{height}" class="stroke-solved" />
          <path d="M{x - 5} {lanes.answer + 3}h10l-5 7z" class="fill-solved" />
          <text
            x={x + (left ? -9 : 9)}
            y={lanes.answer + 12}
            text-anchor={left ? "end" : "start"}
            class="fill-ink text-xs"
          >
            Flag observed{answer.turn ? `, turn ${answer.turn}` : ""}
          </text>
        </g>
      {/if}
    </svg>
    <div class="relative mt-1 h-4">
      {#each marks as mark, index (mark)}
        {#if mark * scale < width - 24}
          <span class={["absolute", index > 0 && "-translate-x-1/2"]} style:left="{mark * scale}px">
            <Value text={clock(mark)} />
          </span>
        {/if}
      {/each}
    </div>
  </div>
</div>

{#if pointer && hovered}
  {@const { model, code } = spanOf(hovered)}
  {@const errors = serverErrors(hovered)}
  <Tip x={pointer.x} y={pointer.y}>
    <p class="font-medium text-ink">Turn {hovered.number}</p>
    <dl class="grid grid-cols-[auto_auto] gap-x-4">
      <dt class="text-dim">Start</dt>
      <dd class="text-right"><Value text={clock(hovered.asked - span.start)} /></dd>
      <dt class="text-dim">Model</dt>
      <dd class="text-right"><Value text={duration(seconds(model))} /></dd>
      <dt class="text-dim">Code</dt>
      <dd class="text-right"><Value text={duration(seconds(code))} /></dd>
      <dt class="text-dim">Requests</dt>
      <dd class="text-right">{count(countRequests(hovered.statuses))}</dd>
    </dl>
    {#if errors}<p class="text-trouble">5xx {count(errors)}</p>{/if}
    {#each outages.filter((outage) => turnAt(turns, outage.start)?.number === hovered.number) as outage, index (index)}
      <p class="text-down">{outage.service} {outage.texts.join(", ")}</p>
    {/each}
  </Tip>
{/if}
