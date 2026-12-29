<script lang="ts">
  import type { RequestPage } from "#lib/api/client.ts";
  import type { Turn } from "#lib/api/schema.ts";
  import type { Compacted } from "#lib/run/compactions.ts";
  import Gaps from "#lib/run/gaps/Gaps.svelte";
  import { missingReply, seconds, turnSpans } from "#lib/run/turns.ts";
  import { duration } from "#lib/ui/format.ts";
  import Frame from "#lib/ui/Frame.svelte";
  import TextButton from "#lib/ui/TextButton.svelte";
  import Value from "#lib/ui/Value.svelte";
  import Callbacks from "./callbacks/Callbacks.svelte";
  import Compaction from "./Compaction.svelte";
  import { hasMore, isEmpty } from "./contents";
  import { TurnLoader } from "./loader.svelte";
  import FlagChecks from "./FlagChecks.svelte";
  import ModelError from "./ModelError.svelte";
  import ModelReply from "./ModelReply.svelte";
  import Packages from "./Packages.svelte";
  import Reasoning from "./Reasoning.svelte";
  import Requests from "./requests/Requests.svelte";
  import ToolCall from "./ToolCall.svelte";
  import TurnHeader from "./TurnHeader.svelte";

  /** One turn of the transcript. Its calls, outputs, requests and callbacks load once it comes near the view. */
  let {
    turn,
    address,
    root,
    start,
    now,
    live,
    harnessEnd,
    flag,
    compacted,
    onjump,
  }: {
    turn: Turn;
    address: string;
    /** The element that scrolls the transcript, or null for the window. */
    root: HTMLElement | null;
    start: number;
    now: number;
    live: boolean;
    harnessEnd: number | null;
    /** Whether this turn produced the first observed flag. */
    flag: boolean;
    /** The input tokens around this turn, if it shortened the context. */
    compacted?: Compacted;
    onjump: (turn: number) => void;
  } = $props();

  const loader = new TurnLoader({
    get turn() {
      return turn;
    },
    get address() {
      return address;
    },
    get live() {
      return live;
    },
  });
  const current = $derived(loader.current);
  const detail = $derived(current?.value);
  const spans = $derived(turnSpans(turn, live ? now : null));
  /** For how many seconds the turn's code has run, or null once it ended. */
  const running = $derived(live && turn.ended === null ? seconds(spans.code) : null);
</script>

<!-- The transcript finds a turn by `data-turn`. Its height is an estimate while the browser skips its content. -->
<section
  data-turn={turn.number}
  aria-label="Turn {turn.number}"
  {@attach loader.watch(root)}
  class="mb-2 border-y border-line bg-panel [contain-intrinsic-size:auto_--spacing(60)] [content-visibility:auto]"
>
  <TurnHeader {turn} {spans} {start} {live} {harnessEnd} {flag} {compacted} {onjump} />

  <div class="grid grid-cols-1 content-start gap-3 px-4 py-3">
    {#if turn.failure}<ModelError failure={turn.failure} body={detail?.error ?? null} />{/if}
    <Reasoning text={turn.thought} />
    {#if !loader.message && !current && hasMore(turn)}
      <div class="grid h-14" aria-hidden="true"><Frame /></div>
    {/if}
    {#if detail?.compaction}<Compaction compaction={detail.compaction} {onjump} />{/if}
    {#each detail?.steps as step, index (index)}<ToolCall {step} {running} />{/each}
    {#if detail && turn.answered}<ModelReply text={detail.answer} />{/if}
    {#if detail?.packages.length}<Packages packages={detail.packages} since={turn.asked} />{/if}
    {#if detail?.flag_checks.total}<FlagChecks checks={detail.flag_checks} since={turn.asked} />{/if}
    {#if current && current.value.chart.bars.length}
      <Requests
        requests={current.value.requests}
        chart={current.value.chart}
        statuses={current.statuses}
        start={turn.asked}
        {address}
        revision={current.revision}
        page={current.page}
        onpage={(next: RequestPage) => (loader.page = next)}
        loading={loader.loading}
      />
    {/if}
    {#if current && current.value.callbacks.length}
      <Callbacks callbacks={current.value.callbacks} total={current.callbacks} start={turn.asked} />
    {/if}
    {#if turn.gaps.length}<Gaps gaps={turn.gaps} />{/if}
    {#if loader.message}
      <p class="text-dim">
        {loader.message}
        <span class="ml-2"><TextButton underlined onclick={loader.retry}>Retry</TextButton></span>
      </p>
    {:else if turn.replied === null}
      <p class="text-dim">
        {missingReply(live)}{#if live}, <Value text={duration(seconds(spans.model))} />{/if}
      </p>
    {:else if detail && isEmpty(turn, detail)}
      <p class="text-dim">Nothing recorded</p>
    {/if}
  </div>
</section>
