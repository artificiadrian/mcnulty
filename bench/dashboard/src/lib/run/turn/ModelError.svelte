<script lang="ts">
  import type { Clipped, Turn } from "#lib/api/schema.ts";
  import { cutOf } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import Toggle from "#lib/ui/Toggle.svelte";
  import { errorLine } from "./contents";

  /** Why the model gave no reply, with the error's exact `body` on request. The body loads with the turn. */
  let { failure, body }: { failure: NonNullable<Turn["failure"]>; body: Clipped | null } = $props();

  let raw = $state(false);
  const line = $derived(errorLine(failure.message));
</script>

<section aria-label="Model error" class="grid grid-cols-1 gap-1">
  <header class="flex min-h-6 items-start gap-3">
    <h3 class="min-w-0 flex-1 py-0.5 font-medium wrap-anywhere text-failed">
      Model error {failure.status}{line && `: ${line}`}
    </h3>
    {#if body?.text && body.text !== line}
      <Toggle pressed={raw} onclick={() => (raw = !raw)}>Raw</Toggle>
    {/if}
  </header>
  {#if raw && body}
    <Frame><LongText text={body.text} lines={body.lines} cut={cutOf(body)} /></Frame>
  {/if}
</section>
