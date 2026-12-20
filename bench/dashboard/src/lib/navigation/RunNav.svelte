<script lang="ts">
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import { resolve } from "$app/paths";
  import { page } from "$app/state";
  import { batchTime } from "../ui/format";
  import { search } from "./here.svelte";
  import { noTurn } from "./view";
  import BatchFacts from "./BatchFacts.svelte";
  import BatchLabel from "./BatchLabel.svelte";
  import StatusMark from "../ui/StatusMark.svelte";

  /** The batch to go back to, the run's attempts, and what the batch ran. */
  let { batch, task, attempt }: { batch: string; task: string; attempt: number } = $props();

  let links = $state<HTMLElement>();
  $effect(() => {
    links
      ?.querySelector(`a[data-attempt="${attempt}"]`)
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  const run = $derived(page.data.run);
  const summary = $derived(page.data.batches.find((other) => other.name === batch));
  const attempts = $derived(
    run && run.attempts.length > 1
      ? run.attempts.map((other) =>
          other.attempt === run.attempt ? { ...other, status: run.status } : other,
        )
      : [],
  );
</script>

<a
  href={resolve(`/[batch]${search(noTurn)}`, { batch })}
  title={["Back to batch", summary?.settings?.name, summary?.settings?.args.join(" ")]
    .filter(Boolean)
    .join("\n")}
  class="flex h-8 min-w-40 items-center gap-2 rounded-md bg-raised pr-3 pl-2 inset-ring inset-ring-selected hover:bg-selected xl:gap-3"
>
  <ChevronLeft class="size-4 shrink-0 text-dim" />
  {#if summary}
    <BatchLabel batch={summary} />
  {:else}
    <span class="font-medium text-ink">{batchTime(batch)}</span>
  {/if}
</a>
{#if attempts.length}
  <nav
    aria-label="Attempts"
    bind:this={links}
    class="ml-1 flex min-w-32 scroll-stable items-center gap-1 overflow-x-auto border-r border-line text-xs"
  >
    <span class="mr-1 text-dim">{attempts.length > 4 ? `${attempts.length} attempts` : "Attempt"}</span>
    {#each attempts as other (other.attempt)}
      <a
        href={resolve(`/[batch]/[...task]/[attempt=attempt]${search(noTurn)}`, {
          batch,
          task,
          attempt: other.attempt,
        })}
        data-attempt={other.attempt}
        aria-current={other.attempt === attempt ? "page" : undefined}
        class={[
          "flex h-8 shrink-0 items-center gap-2 rounded-md px-2 font-medium",
          other.attempt === attempt ? "bg-selected text-ink" : "text-dim hover:bg-hover hover:text-ink",
        ]}
      >
        <StatusMark status={other.status} />{other.attempt}
      </a>
    {/each}
  </nav>
{/if}
{#if summary}<BatchFacts batch={summary} run />{/if}
