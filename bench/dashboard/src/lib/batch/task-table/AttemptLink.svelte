<script lang="ts">
  import type { BatchRun } from "#lib/api/schema.ts";
  import Strip from "#lib/batch/Strip.svelte";
  import { endingOf } from "#lib/batch/tasks.ts";
  import { runPath } from "#lib/navigation/here.svelte.ts";
  import { statuses } from "#lib/outcome/status.ts";
  import Unread from "#lib/outcome/Unread.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import { besideMark } from "./columns";
  import { atLink, type Pointer } from "./pointer";

  /** `tip` is the id of the tooltip while it describes this attempt. */
  let {
    run,
    batch,
    task,
    repeat,
    faded,
    tip,
    onattempt,
  }: {
    run: BatchRun;
    batch: string;
    /** The name of the task, without its suite. */
    task: string;
    repeat: number;
    faded: boolean;
    tip: string | undefined;
    onattempt: (at: Pointer | null) => void;
  } = $props();

  const ending = $derived(endingOf(run));
  const beside = $derived(besideMark(repeat));

  function hover(event: PointerEvent) {
    if (event.pointerType === "mouse")
      onattempt({ task: run.task, attempt: run.attempt, x: event.clientX, y: event.clientY });
  }
</script>

<!-- Without z-10 the task link, which covers the whole row, takes the clicks. -->
<a
  href={runPath(batch, run)}
  aria-label="{task}, attempt {run.attempt}, {statuses[run.status].word.toLowerCase()}{ending
    ? `, ${ending.toLowerCase()}`
    : ''}"
  aria-describedby={tip}
  onfocus={(event) => onattempt(atLink(event.currentTarget, run))}
  onblur={() => onattempt(null)}
  onkeydown={(event) => {
    if (event.key === "Escape") onattempt(null);
  }}
  onpointermove={hover}
  onpointerleave={() => onattempt(null)}
  class={[
    "relative z-10 flex h-6 min-w-0 items-center gap-1 rounded-sm px-1 hover:bg-edge/70",
    beside.strip && "flex-1",
    faded && "opacity-50 hover:opacity-100 focus-visible:opacity-100",
  ]}
>
  <StatusMark status={run.status} />
  {#if beside.ending}
    <span class="min-w-0 flex-1 truncate text-dim" title={ending ?? undefined}>
      {ending}
    </span>
  {/if}
  {#if beside.strip}
    <span class={["shrink-0", repeat === 1 ? "w-40" : "w-10 2xl:w-16"]}>
      {#if run.read}<Strip {run} />{:else}<Unread wide />{/if}
    </span>
  {/if}
</a>
