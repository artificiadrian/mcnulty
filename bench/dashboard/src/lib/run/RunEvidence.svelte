<script lang="ts">
  import type { RunDetail } from "../api/schema";
  import { duration, money } from "../ui/format";
  import { resultText, statuses } from "../ui/status";
  import Value from "../ui/Value.svelte";
  import { secondsBetween } from "./timeline";

  let { run }: { run: RunDetail } = $props();
  const sources = { answer: "report.md", proxy: "proxy log", output: "other output" };
  const answer = $derived(run.saved_answer);
  const error = $derived(run.status === "error");
  const seen = $derived(run.observation);
  const discovered = $derived(secondsBetween(run.harness_started, seen?.time ?? null));
</script>

<section aria-label="Run evidence" class="min-h-0 flex-1 scroll-stable overflow-y-auto">
  <div class="min-h-full divide-y divide-line border-r border-line">
    {#if resultText(run)}
      <div class="px-6 py-4">
        <h2 class={["mb-2 font-medium", error ? statuses.error.color : "text-ink"]}>
          {error ? "Error detail" : "Result detail"}
        </h2>
        <pre class="font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap">{resultText(run)}</pre>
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
      <h2 class="mb-2 flex items-center gap-3 font-medium text-ink">
        Final report
        <span class="font-mono text-xs text-dim">out/workspace/report.md</span>
        {#if answer && typeof answer !== "string" && answer.truncated}
          <span class="text-xs text-text">Preview truncated</span>
        {/if}
      </h2>
      {#if !answer}
        <p class="text-xs text-dim">
          {run.status === "waiting" || run.status === "running" ? "Pending" : "No saved report"}
        </p>
      {:else if typeof answer === "string"}
        <p class="text-xs text-dim">{answer === "missing" ? "Missing file" : "File unavailable"}</p>
      {:else if !answer.text}
        <p class="text-xs text-dim">Empty file</p>
      {:else}
        <pre class="font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap text-ink">{answer.text}</pre>
      {/if}
    </div>
  </div>
</section>
