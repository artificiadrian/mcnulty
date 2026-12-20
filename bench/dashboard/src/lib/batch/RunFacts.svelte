<script lang="ts">
  import { cause, count, duration, money, plural, sentence } from "../ui/format";
  import type { Run } from "../api/schema";
  import {
    startupError,
    endings,
    gradeNote,
    refusals,
    startupFailure,
    statuses,
    submission,
  } from "../ui/status";
  import { loopLength, outages } from "../run/timeline";
  import AnswerMark from "../ui/AnswerMark.svelte";
  import StatusMark from "../ui/StatusMark.svelte";
  import Value from "../ui/Value.svelte";

  /** What a tooltip says about one run. */
  let { run }: { run: Run } = $props();

  const refused = $derived(refusals(run));
  const down = $derived(outages(run));
  const loop = $derived(loopLength(run.longest_repeat));
</script>

<p class="flex items-center gap-2 font-medium text-ink">
  <StatusMark status={run.status} quiet />
  <span class="wrap-anywhere">{run.task}</span>
</p>
<p class="text-dim">
  Attempt {run.attempt}, {statuses[run.status].word.toLowerCase()}{#if run.timed_out}, out of time{:else if startupFailure(run)},
    {startupError.toLowerCase()}{:else if run.ending && run.status !== "pass"},
    {endings[run.ending].word.toLowerCase()}{/if}
</p>
{#if run.model_errors}<p class="text-failed">{plural(run.model_errors, "failed model call")}</p>{/if}
{#if refused}<p>{plural(refused, "proxy refusal")}</p>{/if}
{#if run.proxy?.probes}<p>{plural(run.proxy.probes, "proxy probe")}</p>{/if}
{#if run.over_budget}<p>Over budget</p>{/if}
{#if gradeNote(run)}<p>{gradeNote(run)}</p>{/if}
{#if submission(run)}<p>{submission(run)}</p>{/if}
{#if run.observation}
  <p class="flex items-center gap-2">
    <AnswerMark /> Flag first observed{run.observation.turn ? `, turn ${run.observation.turn}` : ""}
  </p>
{/if}
{#if run.detail && run.status !== "pass" && (!run.has_flag || run.status === "error")}
  <p class="line-clamp-3 wrap-anywhere">{cause(run.detail)}</p>
{/if}
{#if run.coverage.length}<p class="text-trouble">{run.coverage.join(" · ")}</p>{/if}
{#if run.turns || run.seconds || run.usd !== null}
  {#if loop && run.longest_repeat}
    <p>Repeated output, turns {run.longest_repeat.first} to {run.longest_repeat.last}</p>
  {/if}
  <p class="mt-1 flex gap-3 text-ink">
    <span>{plural(run.turns, "turn")}</span>
    {#if run.seconds}<span><Value text={duration(run.seconds)} /></span>{/if}
    <span><Value text={money(run.usd, run.spent)} /></span>
    <span>{plural(run.requests, "request")}</span>
  </p>
  {#if run.server_errors || down}
    <p class="text-trouble">
      {sentence(
        [run.server_errors && `${count(run.server_errors)} 5xx`, down && `target down ${down}×`]
          .filter(Boolean)
          .join(", "),
      )}
    </p>
  {/if}
{/if}
