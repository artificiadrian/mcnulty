<script lang="ts">
  import type { RequestBars } from "#lib/api/schema.ts";
  import { milliseconds } from "#lib/ui/format.ts";
  import { drawBars, slowestOf } from "./requests";

  /** A bar for each request of a turn in order. A click picks the request under it. */
  let {
    chart,
    open,
    onpick,
  }: {
    chart: RequestBars;
    /** The index of the opened request. */
    open: number | null;
    onpick: (index: number) => void;
  } = $props();

  const height = 28;

  let width = $state(0);
  const pitch = $derived(Math.min(10, width / chart.bars.length));
  const slowest = $derived(slowestOf(chart.bars));
  const paths = $derived(drawBars(chart.bars, pitch, height));

  function pick(event: MouseEvent & { currentTarget: SVGSVGElement }) {
    const bar = Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left) / pitch);
    if (chart.bars[bar]) onpick(bar * chart.size);
  }
</script>

<div class="mb-2 flex gap-2 text-xs/4 text-dim">
  <div class="min-w-0 flex-1" bind:clientWidth={width}>
    <!-- The rows below are buttons for the same requests. -->
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
    <svg
      {width}
      {height}
      class="block cursor-pointer"
      role="img"
      aria-label="Response time of each request in order, the longest {milliseconds(slowest)}"
      onclick={pick}
    >
      <rect {width} {height} class="fill-transparent" />
      <path d={paths.calm} class="fill-faint" />
      <path d={paths.refused} class="fill-text" />
      <path d={paths.failed} class="fill-trouble" />
      {#if open !== null}
        <rect x={Math.floor(open / chart.size) * pitch - 1} width={pitch} {height} class="fill-accent/40" />
      {/if}
    </svg>
  </div>
  <span class="w-24 shrink-0">Response time, up to {milliseconds(slowest)}</span>
</div>
