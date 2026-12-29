<script lang="ts">
  import { partRows } from "#lib/api/client.ts";
  import type { Hit } from "#lib/api/schema.ts";
  import Pager from "#lib/ui/Pager.svelte";
  import Scroller from "#lib/ui/Scroller.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import { hitCount, placeName, shortExcerpt, summary } from "./hits";

  /** What a search found, one row for each place in a turn. */
  let {
    text,
    result,
    loading,
    failed,
    onretry,
    onopen,
  }: {
    /** The text that is searched for. */
    text: string;
    /** The last result, also while the next one loads. */
    result: { hits: Hit[]; partial: boolean } | undefined;
    loading: boolean;
    failed: boolean;
    onretry: () => void;
    onopen: (hit: Hit) => void;
  } = $props();

  // Another search starts at its first result.
  let first = $derived.by(() => {
    void text;
    return 0;
  });
  let opened = $derived.by<string | undefined>(() => {
    void text;
    return undefined;
  });
  const hits = $derived(result?.hits ?? []);
  const shown = $derived(hits.slice(first, first + partRows));

  function key({ turn, place }: Hit) {
    return `${turn} ${place}`;
  }

  function open(hit: Hit) {
    opened = key(hit);
    onopen(hit);
  }
</script>

<div role="status" class="shrink-0 border-b border-line px-3 py-2 text-xs/5 text-dim">
  {#if failed}
    Search unavailable <span class="ml-2"><TextButton underlined onclick={onretry}>Retry</TextButton></span>
  {:else if loading || !result}
    Searching
  {:else}
    <p class="text-text">{summary(hits)}</p>
    {#if result.partial}<p>Only samples of bodies saved</p>{/if}
  {/if}
</div>
<Scroller>
  <ol class={["text-xs", loading && "opacity-50"]}>
    {#each shown as hit (key(hit))}
      {@const excerpt = shortExcerpt(hit.excerpt)}
      <li class="border-b border-line">
        <button
          type="button"
          aria-current={opened === key(hit) ? "true" : undefined}
          onclick={() => open(hit)}
          class={[
            "relative grid w-full grid-cols-1 px-3 py-1 text-left leading-5 -outline-offset-2",
            opened === key(hit)
              ? "bg-selected before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-accent"
              : "hover:bg-hover",
          ]}
        >
          <span class="flex gap-3">
            <span class="text-ink">Turn {hit.turn}</span>
            <span class="flex-1 text-text">{placeName(hit.place)}</span>
            <span class="text-dim">{hitCount(hit)}</span>
          </span>
          <span class="truncate font-mono text-dim">
            {excerpt.before}<mark class="bg-transparent font-medium text-ink">
              {excerpt.match}
            </mark>{excerpt.after}
          </span>
        </button>
      </li>
    {/each}
  </ol>
  <Pager
    {first}
    shown={shown.length}
    total={hits.length}
    size={partRows}
    loading={false}
    onpage={(next: number) => (first = next)}
  />
</Scroller>
