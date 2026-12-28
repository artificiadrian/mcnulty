<script lang="ts">
  import { clock, plural } from "#lib/ui/format.ts";
  import type { RunDetail, Turn } from "#lib/api/schema.ts";
  import { contextPath } from "./context";
  import { labelStretch, outline, placeLabels, sideOf, type LabelSize } from "./marks";
  import { binTraffic, callbackPath, coverage, requestPaths, spanPath, ticks, turnAt } from "./scale";
  import { compactions } from "#lib/run/compactions.ts";
  import { groupSpan, turnSpans } from "#lib/run/turns.ts";
  import { findOutages } from "#lib/outcome/outages.ts";
  import { loopLength } from "#lib/outcome/repeats.ts";
  import Value from "#lib/ui/Value.svelte";
  import Tip from "#lib/ui/Tip.svelte";
  import MarkLabel from "./MarkLabel.svelte";
  import TurnTip from "./TurnTip.svelte";

  /** The whole run on one time axis. A click selects the turn at that time. */
  let {
    run,
    now,
    selected,
    onselect,
  }: { run: RunDetail; now: number; selected: number | null; onselect: (turn: number) => void } = $props();

  // Each lane is a 16 pixel row, as tall as its label, and draws a 12 pixel bar in the middle.
  const lanes = { answer: 0, model: 16, code: 32, context: 48, requests: 64 };
  const row = 16;
  const bar = 12;
  const slice = 4;
  const labels = {
    flag: { room: 190, gap: 9 },
    repeats: { room: 220, gap: 6 },
    compacted: { room: 72, gap: 6 },
  } satisfies Record<string, LabelSize>;

  // A run without callbacks has no lane for them.
  const extra = $derived(
    run.callbacks ? { callbacks: 80, target: 96, height: 112 } : { callbacks: null, target: 80, height: 96 },
  );
  const height = $derived(extra.height);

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
  const bins = $derived(width ? binTraffic(run.traffic, span, Math.ceil(width / slice)) : []);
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

  const barOf = (lane: number) => ({ top: lane + (row - bar) / 2, height: bar });
  const compacted = $derived(compactions(turns));
  const isCompacted = (number: number) => compacted.some(({ turn }) => turn === number);
  // A compaction runs no code, so it only has the outline that replaces its model block.
  const working = $derived(spans.filter((turn) => !isCompacted(turn.number)));
  const model = $derived(
    spanPath(
      working.map((turn) => turn.model),
      span.start,
      scale,
      barOf(lanes.model),
    ),
  );
  const code = $derived(
    spanPath(
      working.map((turn) => turn.code).filter(({ start, end }) => end > start),
      span.start,
      scale,
      barOf(lanes.code),
    ),
  );
  const context = $derived(contextPath(turns, until, span.start, scale, barOf(lanes.context)));
  /** The label of the flag or, without one, of the repeated output. */
  const landmark = $derived.by(() => {
    const label = answer
      ? { x: at(answer.time), ...labels.flag }
      : loop && { x: at(loop.start), ...labels.repeats };
    return label && { ...label, side: sideOf(label.x, label.room, width) };
  });
  const breaks = $derived.by(() => {
    const blocks = spans
      .filter((turn) => isCompacted(turn.number))
      .map((turn) => ({ turn: turn.number, ...outline(turn.model, span.start, scale, barOf(lanes.model)) }));
    const sides = placeLabels(
      blocks.map((block) => block.right),
      labels.compacted.room,
      landmark ? [labelStretch(landmark.x, landmark.room, landmark.side)] : [],
      width,
    );
    return blocks.map((block, index) => ({ ...block, side: sides[index] ?? null }));
  });
  const requests = $derived(requestPaths(bins, slice, barOf(lanes.requests)));
  const callbacks = $derived(
    extra.callbacks === null ? "" : callbackPath(bins, slice, barOf(extra.callbacks)),
  );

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
    <span class="absolute" style:top="{lanes.context}px">Context</span>
    <span class="absolute" style:top="{lanes.requests}px">Requests</span>
    {#if extra.callbacks !== null}
      <span class="absolute" style:top="{extra.callbacks}px">Callbacks</span>
    {/if}
    <span class="absolute" style:top="{extra.target}px">Target</span>
  </div>
  <div class="min-w-0 flex-1" bind:clientWidth={width}>
    <!-- The list of turns below offers the same choice as buttons, so this chart needs no keyboard way in. -->
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
    <svg
      {width}
      {height}
      class="block cursor-pointer overflow-visible"
      role="img"
      aria-label="Model time, code time, context, requests and target outages of {plural(
        turns.length,
        'turn',
      )}{compacted.length ? `, ${plural(compacted.length, 'compaction')}` : ''}{run.callbacks
        ? `, ${plural(run.callbacks, 'callback')}`
        : ''}"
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
        {#if !answer && landmark}
          <MarkLabel {...landmark} y={lanes.answer + 12}>
            Repeated output, turns {loop.first} to {loop.last}
          </MarkLabel>
        {/if}
      {/if}
      {@render band(pointer?.turn ?? null, "fill-selected/70")}
      {@render band(selected, "fill-edge/80")}
      <path d={model} class="fill-accent/80" />
      <path d={code} class="fill-code" />
      <path d={context} class="fill-none stroke-dim" />
      <path d={requests.calm} class="fill-faint" />
      <path d={requests.failed} class="fill-trouble" />
      <path d="M0 {lanes.requests + row - 1.5}H{width}" class="stroke-edge" />
      <path d={callbacks} class="fill-ink" />
      <path d="M0 {extra.target + row / 2}H{width}" class="stroke-line" stroke-width="2" />
      {#each outages as outage, index (index)}
        <rect
          x={at(outage.start)}
          y={extra.target + 2}
          width={Math.max(3, (outage.end - outage.start) * scale)}
          height={bar}
          rx="1"
          class="fill-down"
        />
      {/each}
      {#each breaks as mark (mark.turn)}
        <rect
          x={mark.left}
          y={mark.top}
          width={mark.width}
          height={mark.height}
          class="fill-none stroke-dim"
        />
        <!-- Without its label, the line stays out of the row where another label can stand. -->
        <path
          d="M{mark.right} {mark.side ? lanes.answer + 3 : lanes.model}V{height}"
          class="stroke-dim"
          stroke-dasharray="3 2"
        />
        {#if mark.side}
          <MarkLabel x={mark.right} y={lanes.answer + 12} gap={labels.compacted.gap} side={mark.side}>
            Compacted
          </MarkLabel>
        {/if}
      {/each}
      {#if answer}
        {@const x = at(answer.time)}
        <g data-observation class:cursor-default={answer.turn === null}>
          <path d="M{x} {lanes.answer + 10}V{height}" class="stroke-solved" />
          <path d="M{x - 5} {lanes.answer + 3}h10l-5 7z" class="fill-solved" />
          {#if landmark}
            <MarkLabel {...landmark} y={lanes.answer + 12}>
              Flag observed{answer.turn ? `, turn ${answer.turn}` : ""}
            </MarkLabel>
          {/if}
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
  <Tip x={pointer.x} y={pointer.y}>
    <TurnTip
      turn={hovered}
      compacted={compacted.find(({ turn }) => turn === hovered.number)}
      spans={spanOf(hovered)}
      since={span.start}
      outages={outages.filter((outage) => turnAt(turns, outage.start)?.number === hovered.number)}
    />
  </Tip>
{/if}
