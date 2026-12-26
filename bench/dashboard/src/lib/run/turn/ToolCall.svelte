<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { cutOf } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import CallOutput from "./CallOutput.svelte";

  /** A call with its output, or an output that no call matches. */
  let {
    step,
    running,
  }: {
    step: TurnDetail["steps"][number];
    /** For how many seconds the turn's code has run, or null once it ended. */
    running: number | null;
  } = $props();

  /** McNulty's tool that shortens its context. It returns no output. */
  const contextTool = "compact";

  const { call, output } = $derived(step);
</script>

<section aria-label={call ? `Call of ${call.name}` : "Output"}>
  <Frame>
    {#if call}
      <h3 class="truncate px-3 pt-2 font-mono text-xs font-medium text-code" title={call.name}>
        {call.name}
      </h3>
      <LongText
        text={call.code.text}
        lines={call.code.lines}
        cut={cutOf(call.code)}
        python={call.language === "python"}
        strong
      />
    {/if}
    {#if output || call?.name !== contextTool}
      <CallOutput {output} matched={call !== null} {running} />
    {/if}
  </Frame>
</section>
