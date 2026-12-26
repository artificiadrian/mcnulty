<script lang="ts">
  import { colorPython } from "../../run/transcript/python";

  let { text, python }: { text: string; python: boolean } = $props();

  const pieces = $derived(python ? colorPython(text) : [{ text, color: "" }]);
</script>

<pre
  class="max-w-3xl rounded-sm bg-raised px-3 py-2 font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap">{#each pieces as { text, color }, index (index)}{#if color}<span
        class={color}>{text}</span
      >{:else}{text}{/if}{/each}</pre>
