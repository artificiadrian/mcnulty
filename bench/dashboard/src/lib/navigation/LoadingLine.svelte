<script lang="ts">
  import { afterNavigate } from "$app/navigation";
  import { navigating } from "$app/state";
  import { changesView } from "./view";

  const loading = $derived(
    navigating.from && navigating.to && changesView(navigating.from.url, navigating.to.url),
  );
  let finishing = $state(false);

  // A fast tab switch can finish before the browser paints the first loading frame.
  afterNavigate(({ from, to }) => {
    if (from && to && changesView(from.url, to.url)) finishing = true;
  });
</script>

{#if loading}
  <div
    role="progressbar"
    aria-label="Loading"
    class="absolute inset-x-0 bottom-0 h-px animate-wait bg-accent"
  ></div>
{:else if finishing}
  <div
    aria-hidden="true"
    class="absolute inset-x-0 bottom-0 h-px animate-finish bg-accent"
    onanimationend={() => (finishing = false)}
  ></div>
{/if}
