<script lang="ts">
  import type { Found } from "#lib/run/found.ts";
  import AgentText from "#lib/ui/markdown/AgentText.svelte";

  /** The text that the model wrote beside its calls or instead of them. */
  let {
    text,
    found,
  }: {
    text: string;
    /** What a search found in it. */
    found?: Found;
  } = $props();
</script>

<div {@attach found?.reveal}><AgentText title="Model reply" {text} open={found !== undefined} /></div>
