<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { unfinished } from "#lib/outcome/status.ts";
  import AgentText from "#lib/ui/markdown/AgentText.svelte";

  /** The report file that the agent saved, or why there is none to show. */
  let { run }: { run: Pick<RunDetail, "saved_answer" | "status"> } = $props();

  const answer = $derived(run.saved_answer);
</script>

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
        {unfinished(run) ? "Pending" : "No saved report"}
      {/if}
    </p>
  {/if}
</div>

{#snippet path()}<span class="font-mono text-xs text-dim">out/workspace/report.md</span>{/snippet}
{#snippet truncated()}<span class="text-xs text-text">Preview truncated</span>{/snippet}
