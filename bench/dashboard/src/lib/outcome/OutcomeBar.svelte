<script lang="ts">
  import { statuses } from "./status";
  import type { outcomeSegments } from "./segments";

  let {
    segments,
    total,
    thick = false,
  }: { segments: ReturnType<typeof outcomeSegments>; total: number; thick?: boolean } = $props();
</script>

<svg aria-hidden="true" class={["w-full rounded-xs bg-line", thick ? "h-2" : "h-1"]}>
  {#each segments as { status, start, size } (status)}
    <rect
      x="{(100 * start) / total}%"
      width="{(100 * size) / total}%"
      height="100%"
      class={["fill-current stroke-page", statuses[status].color]}
    />
  {/each}
</svg>
