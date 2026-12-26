<script lang="ts">
  /** Characters exactly as they were written. */
  let { text }: { text: string } = $props();
</script>

<pre class="font-mono text-xs/5 wrap-anywhere whitespace-pre-wrap">{text}</pre>
