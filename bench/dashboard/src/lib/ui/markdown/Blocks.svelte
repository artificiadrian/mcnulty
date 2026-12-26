<script lang="ts">
  import Blocks from "./Blocks.svelte";
  import CodeBlock from "./CodeBlock.svelte";
  import Inlines from "./Inlines.svelte";
  import type { Block } from "./parse";
  import ExactText from "#lib/ui/ExactText.svelte";
  import Table from "./Table.svelte";

  /** `tight` for the blocks of a list item. */
  let { blocks, tight = false }: { blocks: Block[]; tight?: boolean } = $props();

  const headings = {
    3: "text-sm font-semibold",
    4: "text-sm font-medium",
    5: "text-xs/5 font-semibold",
    6: "text-xs/5 font-medium",
  };
</script>

<div class={["grid grid-cols-1", tight ? "gap-1" : "gap-2"]}>
  {#each blocks as block, index (index)}
    {#if block.type === "paragraph"}
      <p class="max-w-3xl"><Inlines nodes={block.children} /></p>
    {:else if block.type === "heading"}
      <svelte:element
        this={`h${block.level}`}
        class={["max-w-3xl text-ink not-first:pt-2", headings[block.level]]}
      >
        <Inlines nodes={block.children} />
      </svelte:element>
    {:else if block.type === "quote"}
      <blockquote class="border-l-2 border-edge pl-3 text-dim"><Blocks blocks={block.children} /></blockquote>
    {:else if block.type === "list"}
      {@const last = (block.start ?? 0) + block.items.length - 1}
      <svelte:element
        this={block.start === null ? "ul" : "ol"}
        start={block.start}
        class={["grid gap-1 marker:text-dim", block.start === null ? "list-disc" : "list-decimal"]}
        style:padding-left={block.start === null
          ? "calc(var(--spacing) * 4)"
          : `calc(${String(last).length}ch + var(--spacing) * 3)`}
      >
        {#each block.items as item, index (index)}
          <li><Blocks blocks={item} tight /></li>
        {/each}
      </svelte:element>
    {:else if block.type === "code"}
      <CodeBlock text={block.text} python={block.python} />
    {:else if block.type === "table"}
      <Table head={block.head} rows={block.rows} />
    {:else if block.type === "rule"}
      <hr class="border-line" />
    {:else}
      <ExactText text={block.text} />
    {/if}
  {/each}
</div>
