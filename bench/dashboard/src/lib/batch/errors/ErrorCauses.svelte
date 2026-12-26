<script lang="ts">
  import { batchPath, here } from "#lib/navigation/here.svelte.ts";
  import { count, plural } from "#lib/ui/format.ts";
  import Scroller from "#lib/ui/Scroller.svelte";
  import type { ErrorGroup } from "./errors";

  /** What ended the errored runs, as links that pick one cause. */
  let {
    batch,
    errors,
    groups,
    selected,
  }: { batch: string; errors: number; groups: ErrorGroup[]; selected: ErrorGroup | undefined } = $props();

  // An address can name a cause that is gone. Then neither a cause nor "All errors" is chosen.
  const all = $derived(!here.view.issue);
</script>

<aside class="sticky top-(--view-top) min-w-0 border-r border-line bg-panel" aria-label="Error causes">
  <div class="flex h-[calc(100dvh-var(--view-top))] flex-col">
    <Scroller>
      <div class="p-3">
        <a
          class={[
            "flex h-8 w-full items-center justify-between rounded-md px-3 font-medium hover:bg-hover",
            all && "bg-selected text-ink",
          ]}
          aria-current={all ? "page" : undefined}
          href={batchPath(batch, { issue: null })}
        >
          All errors <span class="text-xs">{count(errors)}</span>
        </a>
        {#each groups as group (group.label)}
          <a
            class={[
              "mt-1 grid w-full gap-1 rounded-md px-3 py-2 text-left text-xs hover:bg-hover",
              group === selected && "bg-selected text-ink",
            ]}
            aria-current={group === selected ? "page" : undefined}
            href={batchPath(batch, { issue: group.id })}
          >
            <span class="line-clamp-2 wrap-anywhere" title={group.label}>{group.label}</span>
            <span class="text-dim">
              {plural(group.attempts.length, "run")} · {plural(group.tasks, "task")}
            </span>
          </a>
        {/each}
      </div>
    </Scroller>
  </div>
</aside>
