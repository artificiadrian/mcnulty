<script lang="ts">
  import type { Clipped, Turn } from "#lib/api/schema.ts";

  /** Why the model gave no reply. The error's `body` loads with the turn. Until then its message stands in. */
  let { failure, body }: { failure: NonNullable<Turn["failure"]>; body: Clipped | null } = $props();
</script>

<section aria-label="Model error" class="text-failed">
  <h3 class="text-xs/5 font-medium">Model error</h3>
  <p class="font-mono text-xs wrap-anywhere whitespace-pre-wrap">
    {failure.status}: {body?.text ?? failure.message}
  </p>
</section>
