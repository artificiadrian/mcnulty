<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Ellipsis from "@lucide/svelte/icons/ellipsis";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Minus from "@lucide/svelte/icons/minus";
  import Square from "@lucide/svelte/icons/square";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import X from "@lucide/svelte/icons/x";
  import type { Status } from "#lib/api/schema.ts";
  import { statuses } from "./status";

  /** `quiet` hides the word from screen readers, for a mark beside its own word. `large` fits a headline. */
  let {
    status,
    quiet = false,
    large = false,
  }: { status: Status; quiet?: boolean; large?: boolean } = $props();

  const icons = {
    pass: Check,
    fail: X,
    error: TriangleAlert,
    cancelled: Square,
    running: LoaderCircle,
    waiting: Ellipsis,
    incomplete: Minus,
  } satisfies Record<Status, unknown>;

  const { word, color, tint } = $derived(statuses[status]);
  const Icon = $derived(icons[status]);
</script>

<span
  class={["grid shrink-0 place-items-center rounded-sm", large ? "size-5" : "size-4", color, tint]}
  aria-label={quiet ? undefined : word}
  role={quiet ? undefined : "img"}
>
  <Icon
    class={["size-3/4", status === "running" && "animate-spin motion-reduce:animate-none"]}
    strokeWidth={3.5}
  />
</span>
