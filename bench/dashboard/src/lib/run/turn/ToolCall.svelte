<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { cutOf } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import LongText from "#lib/ui/LongText.svelte";
  import type { Found } from "#lib/run/found.ts";
  import CallOutput from "./CallOutput.svelte";

  /** A call with its output, or an output that no call matches. */
  let {
    step,
    running,
    found,
  }: {
    step: TurnDetail["steps"][number];
    /** For how many seconds the turn's code has run, or null once it ended. */
    running: number | null;
    /** What a search found in the code or output of one of the turn's calls. */
    found?: Found;
  } = $props();

  /** McNulty's tool that shortens its context. It returns no output. */
  const contextTool = "compact";

  const { call, output } = $derived(step);
  const inCode = $derived(found && found.id === call?.id ? found : undefined);
  const inOutput = $derived(found && found.id === output?.id ? found : undefined);
</script>

<section aria-label={call ? `Call of ${call.name}` : "Output"}>
  <Frame>
    {#if call}
      <h3 class="truncate px-3 pt-2 font-mono text-xs font-medium text-code" title={call.name}>
        {call.name}
      </h3>
      <div {@attach inCode?.reveal}>
        <LongText
          text={call.code.text}
          lines={call.code.lines}
          cut={cutOf(call.code)}
          python={call.language === "python"}
          strong
          open={inCode !== undefined}
        />
      </div>
    {/if}
    {#if output || call?.name !== contextTool}
      <CallOutput {output} matched={call !== null} {running} found={inOutput} />
    {/if}
  </Frame>
</section>
