<script lang="ts">
  import { colorPython } from "./python";

  /** Characters exactly as they were written. */
  let { text, python = false }: { text: string; python?: boolean } = $props();

  const pieces = $derived(python ? colorPython(text) : [{ text, color: "" }]);
</script>

<pre
  class="font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap">{#each pieces as { text, color }, index (index)}{#if color}<span
        class={color}>{text}</span
      >{:else}{text}{/if}{/each}</pre>
