<script lang="ts">
  import type { TurnDetail } from "#lib/api/schema.ts";
  import { bytes, offset } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import Value from "#lib/ui/Value.svelte";
  import PartHeading from "./PartHeading.svelte";

  /** The Python packages that the agent downloaded, with their times after `since`. */
  let { packages, since }: { packages: TurnDetail["packages"]; since: number } = $props();
</script>

<section aria-label="Packages downloaded">
  <PartHeading title="Packages downloaded" over="list" />
  <Frame>
    <ol class="text-xs">
      {#each packages as { time, file, size }, index (index)}
        <li class="flex h-7 items-center gap-3 border-line px-3 not-first:border-t">
          <span class="w-12 shrink-0 text-right text-dim">
            <Value text={offset(time - since)} />
          </span>
          <span class="min-w-0 flex-1 truncate font-mono text-text" title={file}>{file}</span>
          <span class="w-16 shrink-0 text-right text-dim">{bytes(size)}</span>
        </li>
      {/each}
    </ol>
  </Frame>
</section>
