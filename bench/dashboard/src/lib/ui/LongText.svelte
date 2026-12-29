<script lang="ts">
  import { tick } from "svelte";
  import CutNote from "./CutNote.svelte";
  import FoldToggle from "./FoldToggle.svelte";
  import { lineCount, openLines, startsFolded } from "./format";
  import ExactText from "./ExactText.svelte";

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
    open = false,
  }: {
    text: string;
    lines?: number;
    cut?: string;
    python?: boolean;
    strong?: boolean;
    /** Whether a long text starts unfolded. */
    open?: boolean;
  } = $props();

  // A live run passes the same value again and again. Only a changed one may undo what the reader chose.
  const start = $derived(open);
  let whole = $derived(start);
  let block: HTMLElement;

  /** After "Show less" the reader would be far below the text, so bring its start back. */
  async function toggle() {
    whole = !whole;
    await tick();
    if (!whole) block.scrollIntoView({ block: "nearest" });
  }
  const long = $derived(startsFolded(text, lines));
  const shown = $derived(
    long && !whole ? text.split("\n").slice(0, openLines).join("\n").slice(0, 3000) : text,
  );
  const hidden = $derived(lines - lineCount(shown));
</script>

<!-- The turn's header sticks above the text. -->
<div bind:this={block} class={["scroll-mt-8 px-3 py-2", strong && !python ? "text-ink" : "text-text"]}>
  <ExactText text={shown} {python} />
</div>
{#if cut && (whole || !long)}<CutNote {cut} />{/if}
{#if long}<FoldToggle open={whole} {hidden} {cut} onclick={toggle} />{/if}
