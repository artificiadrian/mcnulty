<script lang="ts">
  import Search from "@lucide/svelte/icons/search";
  import { snapshot } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { batchTime, count, limits, percent } from "#lib/ui/format.ts";
  import Notice from "#lib/ui/Notice.svelte";
  import Value from "#lib/ui/Value.svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  let toolbarHeight = $state(0);
  let query = $state("");
  let against = $state<string | null>(null);
  snapshot({
    capture: () => ({ query, against }),
    restore: (state) => ({ query, against } = state),
  });

  const batches = $derived(data.batches);
  const newest = $derived(batches[0]);
  const baseline = $derived(batches.find((batch) => batch.name === against));
  const starts = $derived(Map.groupBy(batches, (batch) => batchTime(batch.name)));
  const visible = $derived.by(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return batches;
    return batches.filter(({ name, settings, scores }) => {
      const fields = [
        name,
        batchTime(name),
        settings?.name,
        settings?.image,
        ...(settings?.args ?? []),
        ...scores.map((score) => score.suite),
      ];
      const text = fields.join(" ").toLowerCase();
      return words.every((word) => text.includes(word));
    });
  });
</script>

<svelte:head><title>Experiments, McNulty Bench</title></svelte:head>

<main class="pb-12">
  {#if newest}
    <div bind:offsetHeight={toolbarHeight} class="sticky top-(--header) z-20 border-b border-line bg-page">
      <div class="flex h-14 items-center gap-3 px-6">
        <h1 class="text-lg font-semibold text-ink">Experiments</h1>
        <span class="text-xs text-dim" aria-live="polite">
          {query ? `${count(visible.length)} of ${count(batches.length)}` : count(batches.length)}
        </span>
        <label class="relative ml-auto">
          <Search class="pointer-events-none absolute top-2 left-2 size-4 text-dim" />
          <input
            type="search"
            aria-label="Find experiments"
            placeholder="Name, suite, image, arguments or date"
            bind:value={query}
            class="h-8 w-72 rounded-md border border-line bg-raised pr-3 pl-8 text-xs text-ink placeholder:text-dim hover:border-edge"
          />
        </label>
        <a
          href={resolve("/[batch]", { batch: newest.name })}
          class="rounded-md bg-raised px-3 text-xs/8 font-medium text-ink inset-ring inset-ring-selected hover:bg-selected"
        >
          Open latest
        </a>
      </div>
      {#if against}
        <div class="flex h-9 items-center gap-3 border-t border-line bg-panel px-6 text-xs text-dim">
          <span class="shrink-0">{baseline ? "Baseline" : "Baseline unavailable"}</span>
          {#if baseline?.settings?.name}
            <strong class="truncate font-medium text-ink">{baseline.settings.name}</strong>
          {/if}
          <span class="shrink-0" title={against}>{batchTime(against)}</span>
          <button
            type="button"
            class="ml-auto shrink-0 text-text hover:underline"
            onclick={() => (against = null)}
          >
            Remove baseline
          </button>
        </div>
      {/if}
    </div>

    {#if visible.length}
      <table
        style:--table-top="calc(var(--header) + {toolbarHeight}px)"
        class="w-full table-fixed border-separate border-spacing-0 text-left text-xs"
        aria-label="Experiments"
      >
        <thead class="sticky top-(--table-top) z-20">
          <tr class="text-dim *:h-8 *:border-b *:border-line *:bg-panel *:px-2 *:font-normal">
            <th scope="col" class="w-30 pl-6!">Started</th>
            <th scope="col">Experiment</th>
            <th scope="col" class="w-26">Status</th>
            <th scope="col" class="w-18 text-right">Repeats</th>
            <th scope="col" class="w-26 text-right">Limits per run</th>
            <th scope="col" class="w-30 pl-6! xl:w-44">Suite</th>
            <th scope="col" class="w-24 text-right" title="Scored tasks / planned tasks">Scored tasks</th>
            <th scope="col" class="w-20 text-right">Score</th>
            <th scope="col" class="w-32 pr-6! text-right">Comparison</th>
          </tr>
        </thead>
        <tbody>
          {#each visible as batch (batch.name)}
            {@const settings = batch.settings}
            {@const time = batchTime(batch.name)}
            {@const selected = batch.name === against}
            {@const label = settings?.name || settings?.image || batch.name}
            <tr class={["relative *:border-b *:border-line *:p-2 hover:bg-hover", selected && "bg-selected"]}>
              <td class="pl-6! wrap-anywhere text-dim">
                {starts.get(time)?.length === 1 ? time : batch.name}
              </td>
              <th scope="row" class="font-normal">
                <a
                  class="block truncate text-sm font-medium text-ink after:absolute after:inset-0 hover:underline"
                  title={[
                    batch.name,
                    settings?.name,
                    settings?.image,
                    settings?.args.join(" "),
                    batch.scores.map((score) => score.suite).join(", "),
                  ]
                    .filter(Boolean)
                    .join("\n")}
                  href={resolve("/[batch]", { batch: batch.name })}
                >
                  {label}
                </a>
                <span class="block truncate font-mono text-dim">
                  {#if settings}
                    {settings.name ? settings.image : ""} {settings.args.join(" ")}
                  {:else}Unknown settings{/if}
                </span>
              </th>
              <td>
                {#if batch.live}
                  <span class="flex items-center gap-2 text-accent">
                    <span class="size-2 rounded-full bg-accent"></span>Running
                  </span>
                {:else if batch.stopped}
                  Stopped early
                {:else}
                  <span class="text-dim">Completed</span>
                {/if}
              </td>
              <td class="text-right">{settings ? count(settings.repeat) : "—"}</td>
              <td class="text-right">
                {#if settings}<Value text={limits(settings)} />{:else}—{/if}
              </td>
              <td class="pl-6!">
                {#each batch.scores as score (score.suite)}
                  <div class="truncate leading-5">{score.suite}</div>
                {:else}—{/each}
              </td>
              <td class="text-right text-dim">
                {#each batch.scores as score (score.suite)}
                  <div class="leading-5">{count(score.scored)}/{count(score.tasks)}</div>
                {:else}—{/each}
              </td>
              <td class="text-right font-medium text-ink">
                {#each batch.scores as score (score.suite)}
                  <div class="text-sm">
                    {#if score.solved === null}n/a{:else}<Value text={percent(score.solved, 1) + "%"} />{/if}
                  </div>
                {:else}—{/each}
              </td>
              <td class="pr-6! text-right">
                {#if baseline && !selected}
                  <a
                    class="relative z-10 rounded-md bg-raised px-2 py-1 text-ink hover:bg-selected"
                    href={resolve(`/[batch]?against=${encodeURIComponent(baseline.name)}`, {
                      batch: batch.name,
                    })}
                  >
                    Compare
                  </a>
                {:else}
                  <button
                    type="button"
                    aria-pressed={selected}
                    class="relative z-10 rounded-md px-2 py-1 text-text hover:bg-selected hover:text-ink"
                    onclick={() => (against = selected ? null : batch.name)}
                  >
                    {selected ? "Baseline" : "Set baseline"}
                  </button>
                {/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    {:else}
      <Notice title="No matching experiments">
        <button type="button" class="text-accent hover:underline" onclick={() => (query = "")}>
          Clear search
        </button>
      </Notice>
    {/if}
  {:else}
    <Notice title="No batches">
      Start one with <code class="font-mono text-text">bench run</code>.
    </Notice>
  {/if}
</main>
