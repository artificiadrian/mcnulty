<script lang="ts">
  import { goto } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { search } from "../navigation/here.svelte";
  import type { Run } from "../api/schema";
  import { loudness } from "../run/timeline";
  import RunFacts from "./RunFacts.svelte";
  import Tip from "../ui/Tip.svelte";

  /** Every run as one bar, in the order they ran. `shown` is null without a filter. */
  let {
    batch,
    runs,
    shown,
    pointed,
  }: { batch: string; runs: Run[]; shown: Set<string> | null; pointed: string | null } = $props();

  const half = 40;
  const widest = 14;

  let width = $state(0);
  let pointer = $state.raw<{ index: number; x: number; y: number } | null>(null);

  const pitch = $derived(Math.min(widest, width / runs.length));
  const bar = $derived(pitch < 3 ? pitch * 0.75 : pitch - Math.max(1, Math.round(pitch * 0.25)));
  const longest = $derived(Math.max(50, ...runs.map((run) => run.turns)));
  const grid = $derived([50, 200, 1000].filter((turns) => turns <= longest));
  const attempts = $derived(
    runs.flatMap(({ attempt }, index) => (attempt === runs[index - 1]?.attempt ? [] : [{ attempt, index }])),
  );
  const hovered = $derived(pointer ? runs[pointer.index] : undefined);

  function size(run: Run) {
    return Math.max(2, loudness(run.turns, longest) * half);
  }

  function rectangle(index: number, top: number, height: number) {
    return `M${(index * pitch).toFixed(2)} ${top.toFixed(1)}h${bar.toFixed(2)}v${height.toFixed(1)}h-${bar.toFixed(2)}z`;
  }

  /** One path per look, so hundreds of runs stay a handful of elements. */
  const shapes = $derived.by(() => {
    const paths = { pass: "", fail: "", error: "", running: "", rest: "" };
    const faded = { pass: "", fail: "", error: "", running: "", rest: "" };
    runs.forEach((run, index) => {
      const target = !shown || shown.has(run.task) ? paths : faded;
      if (run.status === "pass") target.pass += rectangle(index, half - 1 - size(run), size(run));
      else if (run.status === "fail") target.fail += rectangle(index, half + 1, size(run));
      else if (run.status === "error") target.error += rectangle(index, half - 4, 8);
      else if (run.status === "running") target.running += rectangle(index, half - size(run), 2 * size(run));
      else target.rest += rectangle(index, half - 0.5, 1);
    });
    return { paths, faded };
  });

  function point(event: PointerEvent & { currentTarget: SVGSVGElement }) {
    const index = Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left) / pitch);
    pointer = index >= 0 && index < runs.length ? { index, x: event.clientX, y: event.clientY } : null;
  }

  function open() {
    if (!hovered) return;
    const { task, attempt } = hovered;
    void goto(resolve(`/[batch]/[...task]/[attempt=attempt]${search()}`, { batch, task, attempt }));
  }
</script>

{#snippet bars(paths: typeof shapes.paths)}
  <path d={paths.pass} class="fill-solved" />
  <path d={paths.fail} class="fill-failed" />
  <path d={paths.error} class="fill-errored" />
  <path d={paths.running} class="fill-accent" />
  <path d={paths.rest} class="fill-faint" />
{/snippet}

<div class="flex gap-3 text-xs/4 text-dim">
  <div class="flex w-10 shrink-0 flex-col justify-between py-2" style:height="{2 * half}px">
    <span>Solved</span>
    <span>Failed</span>
  </div>
  <div class="min-w-0 flex-1" bind:clientWidth={width}>
    <!-- The table below holds the same runs as links, so this chart needs no keyboard way in. -->
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
    <svg
      {width}
      height={2 * half}
      class={["block", hovered && "cursor-pointer"]}
      role="img"
      aria-label="Result and turns of {runs.length} runs"
      onpointermove={point}
      onpointerdown={point}
      onpointerleave={() => (pointer = null)}
      onclick={open}
    >
      {#each grid as turns (turns)}
        {@const offset = loudness(turns, longest) * half}
        <path d="M0 {half - offset}H{width}M0 {half + offset}H{width}" class="stroke-line" />
      {/each}
      {#each attempts.slice(1) as { index } (index)}
        <path d="M{index * pitch} 0V{2 * half}" class="stroke-edge" />
      {/each}
      {#if pointer}
        <rect x={pointer.index * pitch} width={Math.max(bar, 1)} height={2 * half} class="fill-edge/60" />
      {/if}
      <g class="opacity-20">{@render bars(shapes.faded)}</g>
      {@render bars(shapes.paths)}
      {#if pointed}
        {#each runs as run, index (index)}
          {#if run.task === pointed}
            <path d="M{index * pitch + bar / 2 - 3} {2 * half}h6l-3 -5z" class="fill-accent" />
          {/if}
        {/each}
      {/if}
    </svg>
    <div class="relative h-4">
      {#each attempts as { attempt, index }, i (index)}
        {@const space = (attempts[i + 1]?.index ?? runs.length) - index}
        {#if attempts.length > 1 && space * pitch >= 72}
          <span class="absolute top-0 whitespace-nowrap" style:left="{index * pitch}px">
            Attempt {attempt}
          </span>
        {/if}
      {/each}
    </div>
  </div>
  <div class="relative w-14 shrink-0" style:height="{2 * half}px" aria-hidden="true">
    {#each grid as turns (turns)}
      <span class="absolute -translate-y-1/2" style:top="{half - loudness(turns, longest) * half + 5}px">
        {turns} turns
      </span>
    {/each}
  </div>
</div>

{#if pointer && hovered}
  <Tip x={pointer.x} y={pointer.y}><RunFacts run={hovered} /></Tip>
{/if}
