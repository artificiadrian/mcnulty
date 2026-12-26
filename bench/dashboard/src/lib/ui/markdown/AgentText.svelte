<script lang="ts">
  import { type Snippet, tick } from "svelte";
  import CutNote from "#lib/ui/CutNote.svelte";
  import FoldToggle from "#lib/ui/FoldToggle.svelte";
  import { opening } from "./opening";
  import Markdown from "./Markdown.svelte";
  import RawSwitch from "./RawSwitch.svelte";
  import ExactText from "#lib/ui/ExactText.svelte";

  /** Markdown that the agent wrote, under its title, with a switch to the exact characters. */
  let {
    title,
    level = 3,
    text,
    cut,
    open = false,
    facts,
  }: {
    title: string;
    /** 2 for a section of the page, 3 inside a turn. */
    level?: 2 | 3;
    text: string;
    /** How much of the text arrived when its end is missing, such as "100K of 2.5M characters". */
    cut?: string;
    /** Whether a long text starts unfolded. */
    open?: boolean;
    /** Short facts beside the title, such as a path. */
    facts?: Snippet;
  } = $props();

  /** The fold in pixels, 18 lines, and how much more shows without folding, 4 lines. */
  const fold = 360;
  const spare = 80;

  let raw = $state(false);
  let whole = $derived(open);
  let height = $state(0);
  let frame: HTMLElement;

  const start = $derived(opening(text));
  const long = $derived(start !== text || height > fold + spare);
  const shown = $derived(whole ? text : start);

  /** After "Show less" the reader would be far below the text, so bring its start back. */
  async function toggle() {
    whole = !whole;
    await tick();
    if (!whole) frame.scrollIntoView({ block: "nearest" });
  }
</script>

<section aria-label={title}>
  <header class={["mb-1 flex min-h-6 items-center gap-3", level === 3 && "text-xs"]}>
    <svelte:element this={`h${level}`} class="font-medium text-ink">{title}</svelte:element>
    {@render facts?.()}
    <span class="ml-auto"><RawSwitch bind:raw /></span>
  </header>
  <!-- The turn's header sticks above the text. -->
  <div bind:this={frame} class="scroll-mt-8 overflow-clip rounded-md border border-line bg-page">
    <div class={["overflow-clip", long && !whole && "max-h-90"]}>
      <div bind:clientHeight={height} class="px-3 py-2">
        {#if raw}<ExactText text={shown} />{:else}<Markdown text={shown} />{/if}
      </div>
    </div>
    {#if cut && (whole || !long)}<CutNote {cut} />{/if}
    {#if long}<FoldToggle open={whole} {cut} onclick={toggle} />{/if}
  </div>
</section>
