<script lang="ts">
  import { statuses } from "../ui/status";
  import type { outcomeSegments } from "#lib/outcome/segments.ts";

  let {
    segments,
    total,
    class: size = "h-1",
  }: { segments: ReturnType<typeof outcomeSegments>; total: number; class?: string } = $props();
</script>

<svg aria-hidden="true" class={["w-full rounded-xs bg-line", size]}>
  {#each segments as { status, start, size } (status)}
    <rect
      x="{(100 * start) / total}%"
      width="{(100 * size) / total}%"
      height="100%"
      class={["fill-current stroke-page", statuses[status].color]}
    />
  {/each}
</svg>
