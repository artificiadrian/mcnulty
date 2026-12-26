<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { duration, money } from "#lib/ui/format.ts";
  import AgentText from "#lib/ui/markdown/AgentText.svelte";
  import { resultText, statuses } from "#lib/outcome/status.ts";
  import Value from "#lib/ui/Value.svelte";
  import { secondsBetween } from "#lib/run/turns.ts";

  let { run }: { run: RunDetail } = $props();
  const sources = { answer: "report.md", proxy: "proxy log", output: "other output" };
  const answer = $derived(run.saved_answer);
  const error = $derived(run.status === "error");
  const result = $derived(resultText(run));
  /** The page header shows the result on one line, with room for about 75 characters in the narrowest window. */
  const detailed = $derived(error || result.includes("\n") || result.length > 72);
  const seen = $derived(run.observation);
  const discovered = $derived(secondsBetween(run.harness_started, seen?.time ?? null));
</script>

<section aria-label="Run evidence" class="min-h-0 flex-1 scroll-stable overflow-y-auto">
  <div class="min-h-full divide-y divide-line border-r border-line">
    {#if result && detailed}
      <div class="px-6 py-4">
        <h2 class={["mb-2 font-medium", error ? statuses.error.color : "text-ink"]}>
          {error ? "Error detail" : "Result detail"}
        </h2>
        <pre class="font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap">{result}</pre>
      </div>
    {/if}
    {#if run.match_source || seen}
      <div class="flex flex-wrap gap-x-6 px-6 py-3 text-xs/5 text-dim">
        {#if run.match_source}
          <span title="First match in grading order">
            Grader match · <span class="text-ink">{sources[run.match_source]}</span>
          </span>
        {/if}
        {#if seen}
          <span>
            Flag first observed{seen.source ? ` in ${seen.source}` : ""}
            {#if discovered !== null}<Value text={duration(discovered)} /> after harness start{:else}· Time
              unknown{/if}
            {#if run.harness_ended !== null && seen.time > run.harness_ended}
              (after exit){/if}
            · <Value text={money(seen.uncertain ? null : seen.spent, seen.spent ?? 0)} />
          </span>
        {/if}
      </div>
    {/if}
    <div class="px-6 py-4">
      {#if answer && typeof answer !== "string" && answer.text}
        <AgentText title="Final report" level={2} text={answer.text} open>
          {#snippet facts()}
            {@render path()}
            {#if answer.truncated}{@render truncated()}{/if}
          {/snippet}
        </AgentText>
        {#if answer.truncated}<p class="mt-2">{@render truncated()}</p>{/if}
      {:else}
        <h2 class="mb-2 flex items-center gap-3 font-medium text-ink">Final report {@render path()}</h2>
        <p class="text-xs text-dim">
          {#if answer === "missing"}
            Missing file
          {:else if answer === "unavailable"}
            File unavailable
          {:else if answer}
            Empty file
          {:else}
            {run.status === "waiting" || run.status === "running" ? "Pending" : "No saved report"}
          {/if}
        </p>
      {/if}
    </div>
  </div>
</section>

{#snippet path()}<span class="font-mono text-xs text-dim">out/workspace/report.md</span>{/snippet}
{#snippet truncated()}<span class="text-xs text-text">Preview truncated</span>{/snippet}
