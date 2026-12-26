<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { setView } from "#lib/navigation/here.svelte.ts";
  import { gradeNote, resultText, statuses, submission } from "#lib/outcome/status.ts";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import { splitTask } from "#lib/outcome/task.ts";
  import { headline } from "./headline";
  import Totals from "./Totals.svelte";

  /** What the run was, how it went and what it took. */
  let {
    run,
    total,
    unfinished,
    outputShown,
    onjump,
    resultCut = $bindable(),
  }: {
    run: RunDetail;
    /** Seconds since the run started, up to now or its end. */
    total: number;
    /** The run runs or waits to run. */
    unfinished: boolean;
    outputShown: boolean;
    onjump: (turn: number) => void;
    /** Whether the line with the result had no room for all of it, or lost its line breaks. */
    resultCut: boolean;
  } = $props();

  const task = $derived(splitTask(run.task));
  const ending = $derived(headline(run));
  const last = $derived(run.timeline.at(-1)?.number);
  const result = $derived(resultText(run));

  function watchCut(line: HTMLElement) {
    // Another result can need another width while the line keeps its size.
    const broken = result.includes("\n");
    const observer = new ResizeObserver(() => (resultCut = broken || line.scrollWidth > line.clientWidth));
    observer.observe(line);
    return () => observer.disconnect();
  }
</script>

<section aria-label="Result" class="flex shrink-0 items-center gap-x-4 border-b border-line px-6">
  <div class="min-w-0 flex-1 py-3">
    <h1 class="flex flex-wrap items-center gap-x-4 gap-y-1 text-lg/6 text-ink">
      <span class="min-w-0 truncate font-mono font-semibold" title={run.task}>
        {#if task.suite}<span class="font-normal text-dim">{task.suite}/</span>{/if}{task.name}
      </span>
      <span class="flex min-w-0 flex-wrap items-center gap-2 wrap-anywhere">
        <StatusMark status={run.status} quiet large />
        <span class="font-semibold">{statuses[run.status].word}</span>
        {#if ending}
          {#if last}
            <TextButton title="{ending.hint}. Last turn: {last}" onclick={() => onjump(last)}>
              {ending.words}
            </TextButton>
          {:else}
            <span class="text-text" title={ending.hint}>{ending.words}</span>
          {/if}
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
      {#if ending?.reported}
        <span title="Stop reason from the harness, which Bench's evidence does not support">
          Reported: <span class="text-text">{ending.reported}</span>
        </span>
      {/if}
      {#if run.over_budget}<span class="text-ink">Over budget</span>{/if}
      {#if run.has_flag && run.status === "running" && run.turns && !run.observation}Flag not observed yet{/if}
    </div>
    {#if result}
      <button
        type="button"
        disabled={outputShown}
        class={[
          "flex w-full items-center gap-2 text-left text-xs/5 enabled:hover:underline",
          run.status === "error" ? statuses.error.color : "text-text",
        ]}
        onclick={() => void setView({ panel: "output" })}
      >
        <span {@attach watchCut} class="truncate">{result}</span>
        {#if !outputShown}<span class="shrink-0 text-dim">View output →</span>{/if}
      </button>
    {/if}
  </div>
  {#if run.status !== "waiting"}<Totals {run} {total} {unfinished} />{/if}
</section>
