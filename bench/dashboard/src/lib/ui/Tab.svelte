<script lang="ts">
  import type { ResolvedPathname } from "$app/types";
  import type { Snippet } from "svelte";

  /** One of the views of a page: a link with `href`, else a button. It takes its weight from the row around it. */
  let {
    selected,
    href,
    onclick,
    children,
  }: { selected: boolean; children: Snippet } & (
    { href: ResolvedPathname; onclick?: never } | { href?: never; onclick: () => void }
  ) = $props();

  const look = $derived([
    "flex h-full items-center gap-2 border-b-2 text-sm",
    selected ? "border-accent text-ink" : "border-transparent text-dim hover:text-ink",
  ]);
</script>

{#if href !== undefined}
  <a {href} aria-current={selected ? "page" : undefined} class={look}>{@render children()}</a>
{:else}
  <button type="button" aria-pressed={selected} {onclick} class={look}>{@render children()}</button>
{/if}
