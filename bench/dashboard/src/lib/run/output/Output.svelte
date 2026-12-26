<script lang="ts">
  import type { RunDetail } from "#lib/api/schema.ts";
  import { resultText, statuses } from "#lib/outcome/status.ts";
  import ExactText from "#lib/ui/ExactText.svelte";
  import Scroller from "#lib/ui/Scroller.svelte";
  import FlagEvidence from "./FlagEvidence.svelte";
  import Report from "./Report.svelte";

  let { run }: { run: RunDetail } = $props();
  const error = $derived(run.status === "error");
  const result = $derived(resultText(run));
  /** The page header shows the result on one line, with room for about 75 characters in the narrowest window. */
  const detailed = $derived(error || result.includes("\n") || result.length > 72);
</script>

<Scroller label="Run evidence">
  <div class="divide-y divide-line">
    {#if result && detailed}
      <div class="px-6 py-4">
        <h2 class={["mb-2 font-medium", error ? statuses.error.color : "text-ink"]}>
          {error ? "Error detail" : "Result detail"}
        </h2>
        <ExactText text={result} />
      </div>
    {/if}
    {#if run.match_source || run.observation}<FlagEvidence {run} />{/if}
    <Report {run} />
  </div>
</Scroller>
