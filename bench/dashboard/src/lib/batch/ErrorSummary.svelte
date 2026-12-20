<script lang="ts">
  import type { Run } from "../api/schema";
  import { here, setView } from "../navigation/here.svelte";
  import { plural } from "../ui/format";
  import StatusMark from "../ui/StatusMark.svelte";
  import { errorGroups } from "./tasks";

  let { runs }: { runs: Run[] } = $props();
  const errors = $derived(errorGroups(runs));
</script>

{#if errors.length}
  <section aria-label="Run errors" class="flex items-start gap-4 border-b border-line px-6 py-1 text-xs">
    <h2 class="flex h-6 shrink-0 items-center gap-2 font-medium text-ink">
      <StatusMark status="error" quiet /> Run errors
    </h2>
    <div class="max-h-24 min-w-0 flex-1 scroll-stable overflow-y-auto">
      <div class="border-r border-line">
        {#each errors as error (error.label)}
          {@const active = here.view.filter === "error" && here.view.query === error.label}
          <button
            type="button"
            title={error.label}
            aria-pressed={active}
            class={[
              "flex h-6 w-full items-center gap-3 rounded-sm px-2 text-left -outline-offset-2 hover:bg-hover",
              active && "bg-selected",
            ]}
            onclick={() => void setView({ filter: "error", query: active ? "" : error.label })}
          >
            <span class="min-w-0 flex-1 truncate text-text">{error.label}</span>
            <span class="shrink-0 text-ink">{plural(error.runs, "run")}</span>
            <span class="w-16 shrink-0 text-right text-dim">{plural(error.tasks, "task")}</span>
          </button>
        {/each}
      </div>
    </div>
  </section>
{/if}
