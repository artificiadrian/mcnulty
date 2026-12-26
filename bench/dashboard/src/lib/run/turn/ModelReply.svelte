<script lang="ts">
  import AgentText from "#lib/ui/markdown/AgentText.svelte";

  /** The text that the model wrote beside its calls or instead of them. */
  let { text }: { text: string } = $props();
</script>

<AgentText title="Model reply" {text} />
