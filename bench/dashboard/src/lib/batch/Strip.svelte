<script lang="ts">
  import type { Run } from "#lib/api/schema.ts";
  import { stripColumns, stripIndex, stripPaths } from "./strip";

  /** A run in small: one bar per turn (several turns in long runs), its height the number of requests. As wide as its place. */
  let { run }: { run: Pick<Run, "strip" | "observation" | "longest_repeat"> } = $props();

  const height = 13;
  const mark = 4;

  const paths = $derived(stripPaths(run.strip, height, run.longest_repeat));
  const answer = $derived(stripIndex(run.strip, run.observation?.turn ?? null));
</script>

<svg
  viewBox="0 {-mark} {stripColumns * 2} {height + mark}"
  preserveAspectRatio="none"
  shape-rendering="crispEdges"
  class="h-4 w-full"
  aria-hidden="true"
>
  <path d={paths.calm} class="fill-faint" />
  <path d={paths.repeated} class="fill-repeat" />
  <path d={paths.failed} class="fill-trouble" />
  {#if answer !== null}
    <path d="M{answer * 2} {-mark}h1v{height + mark}h-1z" class="fill-solved" />
    <path d="M{answer * 2} {-mark}h6v4h-6z" class="fill-solved" />
  {/if}
</svg>
