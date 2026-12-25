<script lang="ts">
  import { tick } from "svelte";
  import { count, lineCount } from "../../ui/format";
  import { colorPython } from "./python";

  /**
   * Long text starts folded, so the parts after it stay near. The frame around it is the caller's.
   * When only the start of a text arrived, `lines` counts the whole and `cut` says how much came, such as
   * "100K of 2.5M characters".
   */
  let {
    text,
    lines = lineCount(text),
    cut,
    python = false,
    strong = false,
  }: { text: string; lines?: number; cut?: string; python?: boolean; strong?: boolean } = $props();

  const most = 18;

  let whole = $state(false);
  let block: HTMLElement;

  /** After "Show less" the reader would be far below the text, so bring its start back. */
  async function toggle() {
    whole = !whole;
    await tick();
    if (!whole) block.scrollIntoView({ block: "nearest" });
  }
  const long = $derived(lines > most + 4 || text.length > 4000);
  const shown = $derived(long && !whole ? text.split("\n").slice(0, most).join("\n").slice(0, 3000) : text);
  const hidden = $derived(lines - lineCount(shown));
  const pieces = $derived(python ? colorPython(shown) : [{ text: shown, color: "" }]);
</script>

<pre
  bind:this={block}
  class={[
    // The turn's header sticks above the text.
    "scroll-mt-8 px-3 py-2 font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap",
    strong && !python ? "text-ink" : "text-text",
  ]}>{#each pieces as { text, color }, index (index)}{#if color}<span class={color}>{text}</span
      >{:else}{text}{/if}{/each}</pre>
{#if cut && (whole || !long)}
  <p class="px-3 pb-2 text-xs text-dim">Cut: only the first {cut} were kept</p>
{/if}
{#if long}
  <button
    type="button"
    onclick={toggle}
    class="sticky bottom-0 flex h-7 w-full items-center gap-2 border-t border-line bg-inherit px-3 text-xs text-dim -outline-offset-2 hover:bg-raised hover:text-ink"
  >
    {#if whole}
      Show less
    {:else}
      <span class="font-mono text-ink">…</span>
      {hidden > 0 ? `${count(hidden)} more lines` : "More"}
      {#if cut}<span class="text-faint">first {cut} kept</span>{/if}
    {/if}
  </button>
{/if}
