<script lang="ts">
  import type { Version } from "#lib/api/schema.ts";
  import { count } from "#lib/ui/format.ts";
  import Value from "#lib/ui/Value.svelte";

  let { prices }: { prices: Version["prices"] } = $props();

  type Rates = Pick<Version["prices"][string], "fresh" | "cached" | "written" | "output">;

  /** Billionths of a USD per token as the price of a million tokens, without a trailing third zero. */
  const dollars = (rate: number) => `$${(rate / 1000).toFixed(3).replace(/0$/, "")}`;
</script>

{#snippet cells(rates: Rates)}
  {#each [rates.fresh, rates.cached, rates.written, rates.output] as rate, i (i)}
    <td class="text-right text-ink"><Value text={dollars(rate)} /></td>
  {/each}
{/snippet}

<table class="w-full max-w-3xl text-left *:*:*:py-2 *:*:*:pr-4">
  <caption class="pb-2 text-left text-dim">Prices per 1M tokens</caption>
  <thead class="text-dim">
    <tr class="border-b border-line">
      <th scope="col" class="font-normal">Model</th>
      <th scope="col" class="text-right font-normal">Input</th>
      <th scope="col" class="text-right font-normal">Cached input</th>
      <th scope="col" class="text-right font-normal">Cache writes</th>
      <th scope="col" class="text-right font-normal">Output</th>
    </tr>
  </thead>
  <tbody>
    {#each Object.entries(prices) as [model, price] (model)}
      <tr class="border-b border-line">
        <th scope="row" class="font-mono font-normal wrap-anywhere text-ink">{model}</th>
        {@render cells(price)}
      </tr>
      {#if price.long_context}
        <tr class="border-b border-line">
          <th scope="row" class="pl-4 font-normal text-dim">
            above {count(price.long_context.above)} input tokens
          </th>
          {@render cells(price.long_context)}
        </tr>
      {/if}
    {/each}
  </tbody>
</table>
