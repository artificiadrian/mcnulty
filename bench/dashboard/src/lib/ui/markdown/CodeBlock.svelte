<script lang="ts">
  import ExactText from "#lib/ui/ExactText.svelte";

  /** A block of code inside Markdown, on a ground of its own. */
  let { text, python }: { text: string; python: boolean } = $props();
</script>

<div class="max-w-3xl rounded-sm bg-raised px-3 py-2"><ExactText {text} {python} /></div>
