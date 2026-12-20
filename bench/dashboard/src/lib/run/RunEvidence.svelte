<script lang="ts">
  import type { RunDetail } from "../api/schema";
  import { plural } from "../ui/format";
  import { statuses } from "../ui/status";

  let { run, onjump }: { run: RunDetail; onjump: (turn: number) => void } = $props();
  const answer = $derived(run.saved_answer);
  const last = $derived(run.timeline.findLast((turn) => turn.failure));
  const reply = $derived(run.timeline.findLast((turn) => turn.answered));
  const error = $derived(run.status === "error");
</script>

{#if run.detail || answer || last || reply}
  <section aria-label="Run evidence" class="shrink-0 border-b border-line px-6 py-1 text-xs">
    {#if run.detail}
      <div class="flex items-start gap-3 py-1">
        <h2 class={["shrink-0 font-medium", error ? statuses.error.color : "text-dim"]}>
          {error ? "Error detail" : "Result detail"}
        </h2>
        <div class="max-h-20 min-w-0 flex-1 scroll-stable overflow-y-auto">
          <p class="border-r border-line pr-2 wrap-anywhere whitespace-pre-wrap text-ink">{run.detail}</p>
        </div>
      </div>
    {/if}
    <div class="flex flex-wrap items-baseline gap-x-5 text-dim">
      {#if answer}
        {#if typeof answer === "string"}
          <span class="leading-6">Saved answer · {answer}</span>
        {:else if !answer.text}
          <span class="leading-6">Saved answer · Empty file</span>
        {:else}
          <details class="min-w-0 flex-1 open:basis-full">
            <summary class="cursor-pointer leading-6 text-text hover:text-ink">
              Saved answer · <span class="font-mono text-dim">out/answer.txt</span>
              {#if answer.truncated}
                · Preview truncated{/if}
            </summary>
            <div class="my-1 max-h-40 scroll-stable overflow-y-auto rounded-md border border-line bg-panel">
              <pre
                class="border-r border-line px-3 py-2 font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap text-ink">{answer.text}</pre>
            </div>
          </details>
        {/if}
      {/if}
      {#if last}
        <button
          type="button"
          class="leading-6 text-failed hover:underline"
          onclick={() => onjump(last.number)}
        >
          {plural(run.model_errors, "model error")} · Last on turn {last.number}
        </button>
      {/if}
      {#if reply}
        <button
          type="button"
          class="leading-6 text-text hover:underline"
          onclick={() => onjump(reply.number)}
        >
          Last model reply · Turn {reply.number}
        </button>
      {/if}
    </div>
  </section>
{/if}
