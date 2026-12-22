<script lang="ts">
  import { resolve } from "$app/paths";
  import { here, search, setView } from "../navigation/here.svelte";
  import { count, duration, money, plural, totalCost } from "../ui/format";
  import { gradeNote, resultText } from "../ui/status";
  import type { Run } from "../api/schema";
  import { attemptId, errorGroups } from "./tasks";
  import Notice from "../ui/Notice.svelte";
  import StatusMark from "../ui/StatusMark.svelte";
  import Value from "../ui/Value.svelte";

  let { batch, errors }: { batch: string; errors: Run[] } = $props();
  const issue = $derived(here.view.issue);
  const groups = $derived(errorGroups(errors, issue));
  const selected = $derived(groups.find((group) => group.id === issue));
  const rows = $derived(issue ? (selected?.attempts ?? []) : errors);
</script>

{#if !errors.length}
  <Notice title="No errored runs" />
{:else}
  <div class="grid grid-cols-[minmax(0,1fr)_minmax(0,3fr)] items-start">
    <aside class="sticky top-(--view-top) min-w-0 border-r border-line bg-panel" aria-label="Error causes">
      <div class="h-[calc(100dvh-var(--view-top))] scroll-stable overflow-y-auto">
        <div class="min-h-full border-r border-line p-3">
          <a
            class={[
              "flex h-8 w-full items-center justify-between rounded-md px-3 font-medium hover:bg-hover",
              !issue && "bg-selected text-ink",
            ]}
            aria-current={!issue ? "page" : undefined}
            href={resolve(`/[batch]${search({ issue: null })}`, { batch })}
          >
            All errors <span class="text-xs">{count(errors.length)}</span>
          </a>
          {#each groups as group (group.label)}
            <a
              class={[
                "mt-1 grid w-full gap-1 rounded-md px-3 py-2 text-left text-xs hover:bg-hover",
                group === selected && "bg-selected text-ink",
              ]}
              aria-current={group === selected ? "page" : undefined}
              href={resolve(`/[batch]${search({ issue: group.id })}`, { batch })}
            >
              <span class="line-clamp-2 wrap-anywhere" title={group.label}>{group.label}</span>
              <span class="text-dim">
                {plural(group.attempts.length, "run")} · {plural(group.tasks, "task")}
              </span>
            </a>
          {/each}
        </div>
      </div>
    </aside>
    <section aria-label="Errored attempts" class="min-w-0">
      {#if !rows.length}
        <Notice title="Error group unavailable">
          <button type="button" onclick={() => void setView({ issue: null })}>Show all errors</button>
        </Notice>
      {:else}
        <div class="flex items-center gap-3 border-b border-line px-6 py-3">
          <StatusMark status="error" quiet />
          <h2 class="min-w-0 flex-1 truncate font-medium text-ink" title={selected?.label}>
            {selected?.label ?? "Errored runs"}
          </h2>
          <span class="shrink-0 text-xs text-dim">{plural(rows.length, "run")} excluded from score</span>
          <span class="shrink-0 text-xs">Cost <Value text={totalCost(rows)} /></span>
        </div>
        <table class="w-full table-fixed text-left text-xs" aria-label="Error details">
          <thead class="sticky top-(--view-top) z-10 bg-page text-dim">
            <tr class="h-8 border-b border-line *:font-normal">
              <th class="w-60 pl-6 xl:w-80">Task</th>
              <th class="w-14 text-center">Attempt</th>
              <th class="pl-4">Error detail</th>
              <th class="w-16 text-right">Time</th>
              <th class="w-24 pr-6 text-right">Cost</th>
            </tr>
          </thead>
          <tbody>
            {#each rows as run (attemptId(run))}
              <tr class="relative border-b border-line/60 hover:bg-hover">
                <th scope="row" class="py-2 pl-6 text-left font-normal">
                  <a
                    class="block font-mono wrap-anywhere text-ink hover:underline"
                    href={resolve(`/[batch]/[...task]/[attempt=attempt]${search()}`, {
                      batch,
                      task: run.task,
                      attempt: run.attempt,
                    })}
                  >
                    {run.task}
                  </a>
                </th>
                <td class="text-center">{run.attempt}</td>
                <td class="py-2 pl-4">
                  <p class="line-clamp-2 wrap-anywhere" title={resultText(run)}>
                    {resultText(run) || "No error detail"}
                  </p>
                  {#if gradeNote(run)}<p class="text-dim">{gradeNote(run)}</p>{/if}
                </td>
                <td class="text-right"><Value text={duration(run.seconds)} /></td>
                <td class="pr-6 text-right"><Value text={money(run.usd, run.spent)} /></td>
              </tr>
            {/each}
          </tbody>
        </table>
      {/if}
    </section>
  </div>
{/if}
