<script lang="ts">
  import { Popover } from "bits-ui";
  import type { Snippet } from "svelte";

  /** The box that a `Popover.Trigger` opens, inside the same `Popover.Root`. `wide` fits a list with details. */
  let {
    align = "start",
    wide = false,
    children,
  }: { align?: "start" | "end"; wide?: boolean; children: Snippet } = $props();
</script>

<Popover.Portal>
  <!-- With the default placement, choosing an item by key or opening the list scrolls the page. -->
  <Popover.Content
    strategy="fixed"
    sideOffset={4}
    {align}
    class={[
      "z-50 rounded-md border border-edge bg-raised",
      wide
        ? "w-3xl max-w-[calc(100vw-(--spacing(8)))] overflow-hidden shadow-xl shadow-black/50 outline-hidden"
        : "max-h-96 w-56 scroll-stable overflow-y-auto shadow-lg",
    ]}
  >
    {@render children()}
  </Popover.Content>
</Popover.Portal>
