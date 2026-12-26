<script lang="ts">
  import type { Snippet } from "svelte";

  /** An action that reads as text. `underlined` marks one inside a sentence, where colour alone would not show it. */
  let {
    onclick,
    tone,
    underlined = false,
    title,
    children,
  }: {
    onclick: () => void;
    tone?: "accent" | "failed" | "repeat";
    underlined?: boolean;
    title?: string;
    children: Snippet;
  } = $props();

  const tones = { accent: "text-accent", failed: "text-failed", repeat: "text-repeat" };
</script>

<button
  type="button"
  {title}
  {onclick}
  class={["shrink-0", tone ? tones[tone] : "text-text", underlined ? "underline" : "hover:underline"]}
>
  {@render children()}
</button>
