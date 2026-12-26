<script lang="ts">
  import Inlines from "./Inlines.svelte";
  import type { Inline } from "./parse";

  /** The parts of a paragraph. Links and images only show where they point; nothing opens or loads. */
  let { nodes }: { nodes: Inline[] } = $props();
</script>

{#each nodes as node, index (index)}
  {#if node.type === "text"}<span class="whitespace-pre-line">
      {node.text}
    </span>{:else if node.type === "strong"}<strong class="font-semibold text-ink">
      <Inlines nodes={node.children} />
    </strong>{:else if node.type === "emphasis"}<em>
      <Inlines nodes={node.children} />
    </em>{:else if node.type === "delete"}<del class="text-dim">
      <Inlines nodes={node.children} />
    </del>{:else if node.type === "code"}<code class="rounded-sm bg-raised px-1 font-mono text-xs text-ink">
      {node.text}
    </code>{:else if node.type === "link"}<Inlines nodes={node.children} />{node.children.length
      ? " "
      : ""}<span class="font-mono text-xs text-dim">{node.address}</span>{:else if node.type === "break"}<br
    />{:else if node.type === "source"}<span class="font-mono text-xs whitespace-pre-wrap">
      {node.text}
    </span>{/if}
{/each}
