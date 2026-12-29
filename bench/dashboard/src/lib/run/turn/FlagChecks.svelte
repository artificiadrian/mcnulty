<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { count, offset } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import Value from "#lib/ui/Value.svelte";
  import PartHeading from "./PartHeading.svelte";

  /** The flags that the agent checked during a turn, with their times after `since`. */
  let { checks, since }: { checks: TurnDetail["flag_checks"]; since: number } = $props();
  const shown = $derived(checks.last.length);
</script>

<section aria-label="Flag checks">
  <PartHeading title="Flag checks" over="list" hint="Approximate turn, assigned by time">
    <span class="text-dim">
      {checks.total > shown ? `Last ${count(shown)} of ${count(checks.total)}` : count(shown)}
    </span>
  </PartHeading>
  <Frame>
    <ol class="text-xs">
      {#each checks.last as { time, correct }, index (index)}
        <li class="flex h-7 items-center gap-3 border-line px-3 not-first:border-t">
          <span class="w-12 shrink-0 text-right text-dim">
            <Value text={offset(time - since)} />
          </span>
          <span class={correct ? "text-solved" : "text-text"}>{correct ? "Correct" : "Wrong"}</span>
        </li>
      {/each}
    </ol>
  </Frame>
</section>
