<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Circle from "@lucide/svelte/icons/circle";
  import Ellipsis from "@lucide/svelte/icons/ellipsis";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Minus from "@lucide/svelte/icons/minus";
  import Square from "@lucide/svelte/icons/square";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import X from "@lucide/svelte/icons/x";
  import type { Status } from "../api/schema";
  import { statuses } from "./status";

  /** `quiet` hides the word from screen readers, for a mark beside its own word. `class` sizes the tile. */
  let {
    status,
    quiet = false,
    class: size = "size-4",
  }: { status: Status; quiet?: boolean; class?: string } = $props();

  const icons = {
    pass: Check,
    fail: X,
    error: TriangleAlert,
    ungraded: Circle,
    cancelled: Square,
    running: LoaderCircle,
    waiting: Ellipsis,
  } satisfies Partial<Record<Status, unknown>>;

  const { word, color, tint } = $derived(statuses[status]);
  const Icon = $derived(status in icons ? icons[status as keyof typeof icons] : Minus);
</script>

<span
  class={["grid shrink-0 place-items-center rounded-sm", size, color, tint]}
  aria-label={quiet ? undefined : word}
  role={quiet ? undefined : "img"}
>
  <Icon
    class={["size-3/4", status === "running" && "animate-spin motion-reduce:animate-none"]}
    strokeWidth={3.5}
  />
</span>
