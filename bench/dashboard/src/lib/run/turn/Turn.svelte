<script lang="ts">
  import { askGroups, paths } from "#lib/api/client.ts";
  import { Latest } from "#lib/api/latest.svelte.ts";
  import type { Turn } from "#lib/api/schema.ts";
  import type { Compacted } from "#lib/run/compactions.ts";
  import type { Found } from "#lib/run/found.ts";
  import Gaps from "#lib/run/gaps/Gaps.svelte";
  import { countRequests, missingReply, seconds, turnSpans } from "#lib/run/turns.ts";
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
  import { asOfCount } from "./revision.svelte";
  import ToolCall from "./ToolCall.svelte";
  import TurnHeader from "./TurnHeader.svelte";

  /** One turn of the transcript. What it holds loads once it comes near the view. */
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
    found,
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
    /** What a search found in this turn. */
    found?: Found;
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
  const requests = $derived(countRequests(turn.statuses));
  const traffic = asOfCount(() => ({
    count: JSON.stringify([turn.statuses, turn.callbacks]),
    revision: turn.revision,
  }));
  /** The groups of the turn's requests and callbacks. A turn that cannot load does not ask for them. */
  const groups = new Latest(askGroups, () =>
    current && requests + turn.callbacks
      ? {
          subject: address,
          version: traffic.revision,
          url: paths.detail(address, traffic.revision, "/groups"),
        }
      : null,
  );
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
    <Reasoning text={turn.thought} found={found?.place === "thought" ? found : undefined} />
    {#if !loader.message && !current && hasMore(turn)}
      <div class="grid h-14" aria-hidden="true"><Frame /></div>
    {/if}
    {#if detail?.compaction}<Compaction compaction={detail.compaction} {onjump} />{/if}
    {#each detail?.steps as step, index (index)}<ToolCall {step} {running} {found} />{/each}
    {#if detail && turn.answered}<ModelReply
        text={detail.answer}
        found={found?.place === "answer" ? found : undefined}
      />{/if}
    {#if detail?.packages.length}<Packages packages={detail.packages} since={turn.asked} />{/if}
    {#if detail?.flag_checks.total}<FlagChecks checks={detail.flag_checks} since={turn.asked} />{/if}
    {#if current && requests}
      <Requests
        {groups}
        statuses={turn.statuses}
        start={turn.asked}
        {address}
        revision={traffic.revision}
        found={found?.place === "request" ? found : undefined}
      />
    {/if}
    {#if current && turn.callbacks}
      <Callbacks
        {groups}
        total={turn.callbacks}
        start={turn.asked}
        {address}
        revision={traffic.revision}
        found={found?.place === "callback" ? found : undefined}
      />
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
