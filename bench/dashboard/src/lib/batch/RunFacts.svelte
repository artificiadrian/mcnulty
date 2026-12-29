<script lang="ts">
  import { count, duration, plural, sentence } from "#lib/ui/format.ts";
  import { runCost } from "#lib/outcome/cost.ts";
  import type { BatchRun } from "#lib/api/schema.ts";
  import { endingWord, gradeNote, refusals, statuses, submission } from "#lib/outcome/status.ts";
  import { loopLength } from "#lib/outcome/repeats.ts";
  import { outages } from "#lib/outcome/outages.ts";
  import FlagMark from "#lib/outcome/FlagMark.svelte";
  import Unread from "#lib/outcome/Unread.svelte";
  import StatusMark from "#lib/outcome/StatusMark.svelte";
  import Value from "#lib/ui/Value.svelte";

  /** What a tooltip says about one run. */
  let { run }: { run: BatchRun } = $props();

  const refused = $derived(refusals(run));
  const down = $derived(run.read ? outages(run) : 0);
  const loop = $derived(run.read ? loopLength(run.longest_repeat) : 0);
</script>

<p class="flex items-center gap-2 font-medium text-ink">
  <StatusMark status={run.status} quiet />
  <span class="wrap-anywhere">{run.task}</span>
</p>
<p class="text-dim">
  Attempt {run.attempt}, {statuses[run.status].word.toLowerCase()}{#if run.timed_out}, out of time{:else if run.read && run.ending && run.status !== "pass"},
    {endingWord(run.ending, run.stop_reason).toLowerCase()}{/if}
</p>
{#if run.read && run.model_errors}<p class="text-failed">
    {plural(run.model_errors, "failed model call")}
  </p>{/if}
{#if refused}<p>{plural(refused, "proxy refusal")}</p>{/if}
{#if run.proxy?.probes}<p>{plural(run.proxy.probes, "proxy probe")}</p>{/if}
{#if run.over_budget}<p>Over budget</p>{/if}
{#if gradeNote(run)}<p>{gradeNote(run)}</p>{/if}
{#if submission(run)}<p>{submission(run)}</p>{/if}
{#if run.read && run.observation}
  <p class="flex items-center gap-2">
    <FlagMark /> Flag first observed{run.observation.turn ? `, turn ${run.observation.turn}` : ""}
  </p>
{/if}
{#if run.reason && run.status !== "pass" && (!run.has_flag || run.status === "error")}
  <p class="line-clamp-3 wrap-anywhere">{sentence(run.reason)}</p>
{/if}
{#if run.read && run.problem}<p class="text-trouble">Timeline {run.problem}</p>{/if}
{#if run.read && run.gaps}<p>{plural(run.gaps, "capture gap")}</p>{/if}
{#if !run.read}
  <p class="mt-1 flex items-center gap-3 text-ink">
    {#if run.seconds}<span><Value text={duration(run.seconds)} /></span>{/if}
    {#if run.usd !== null}<span><Value text={runCost(run)} /></span>{/if}
    <span class="flex items-center gap-2 text-dim"><Unread /> Reading timeline</span>
  </p>
{:else if run.turns || run.seconds || run.usd !== null}
  {#if loop && run.longest_repeat}
    <p>Repeated output, turns {run.longest_repeat.first} to {run.longest_repeat.last}</p>
  {/if}
  <p class="mt-1 flex gap-3 text-ink">
    <span>{plural(run.turns, "turn")}</span>
    {#if run.seconds}<span><Value text={duration(run.seconds)} /></span>{/if}
    <span><Value text={runCost(run)} /></span>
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
