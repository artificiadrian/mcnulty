<script lang="ts">
  import { isHttpError } from "@sveltejs/kit";
  import { untrack } from "svelte";
  import { askTurn, paths, type RequestPage, previewRows } from "../../api/client";
  import { bytes, clock, compact, count, duration, lineCount, offset } from "../../ui/format";
  import type { Turn, TurnDetail } from "../../api/schema";
  import { missingReply, seconds, turnCost, turnSpans } from "../timeline";
  import AnswerMark from "../../ui/AnswerMark.svelte";
  import Value from "../../ui/Value.svelte";
  import LongText from "./LongText.svelte";
  import RequestList from "./RequestList.svelte";

  /** One turn of the transcript. Its calls, outputs and requests load once it comes near the view. */
  let {
    turn,
    address,
    root,
    start,
    now,
    live,
    harnessEnd,
    answer,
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
    answer: boolean;
    onjump: (turn: number) => void;
  } = $props();

  /** McNulty's tool that shortens its context. It returns no output. */
  const contextTool = "compact";

  let near = $state(false);
  const revision = $derived(turn.revision);
  let result = $state.raw<{
    address: string;
    revision: string;
    statuses: Turn["statuses"];
    value: TurnDetail;
    page: RequestPage;
  }>();
  let failure = $state.raw<{ url: string; message: string }>();
  let page = $state.raw<RequestPage>({ first: 0, limit: previewRows, errorsOnly: false });
  const url = $derived(paths.page(address, revision, page));
  const message = $derived(failure?.url === url ? failure.message : undefined);
  const current = $derived(
    result?.address === address && (live || result.revision === revision) ? result : undefined,
  );
  const detail = $derived(current?.value);
  let retry = $state(0);

  function watch(element: HTMLElement) {
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        near = true;
        observer.disconnect();
      },
      { root, rootMargin: "1500px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }

  $effect(() => {
    if (!near) return;
    void retry;
    const requested = url;
    const snapshot = { address, revision, page, statuses: untrack(() => turn.statuses) };
    const running = live;
    let gone = false;
    let timer: ReturnType<typeof setTimeout>;
    async function load(again: boolean) {
      try {
        const value = await askTurn(fetch, requested);
        if (!gone) {
          result = { ...snapshot, value };
          failure = undefined;
        }
      } catch (error) {
        if (gone) return;
        if (running && !again && (isHttpError(error, 404) || isHttpError(error, 409))) {
          timer = setTimeout(() => void load(true), 500);
          return;
        }
        failure = {
          url: requested,
          message: isHttpError(error, 404) ? "Turn not found" : "Turn unavailable",
        };
      }
    }
    void load(false);
    return () => {
      clearTimeout(timer);
      gone = true;
    };
  });

  const open = $derived(live && turn.ended === null);

  function cutOf({ text, chars }: { text: string; chars: number }) {
    return chars > text.length ? `${compact(text.length)} of ${compact(chars)} characters` : undefined;
  }
  const spans = $derived(turnSpans(turn, live ? now : null));
  /** Models start a summary with a title in two pairs of asterisks. */
  const thoughts = $derived(
    turn.thought
      .split(/\n\s*\n/)
      .map((part) => part.trim())
      .filter(Boolean)
      .map((text) => ({ title: /^\*\*(.+)\*\*$/.exec(text)?.[1], text })),
  );
  const pending = $derived(
    !message &&
      !current &&
      (turn.first_line !== "" || turn.compaction || turn.answered || turn.output_count > 0),
  );
  const empty = $derived(
    detail &&
      !turn.thought &&
      !turn.answered &&
      !turn.failure &&
      !turn.compaction &&
      !detail.steps.length &&
      !detail.chart.bars.length &&
      !detail.packages.length,
  );
</script>

<section
  data-turn={turn.number}
  aria-label="Turn {turn.number}"
  {@attach watch}
  class="mb-2 border-y border-line bg-panel [contain-intrinsic-size:auto_--spacing(60)] [content-visibility:auto]"
>
  <header class="sticky top-0 z-10 flex h-8 items-center gap-3 border-b border-line bg-raised px-4 text-xs">
    <h2 class="font-semibold text-ink">Turn {turn.number}</h2>
    {#if answer}
      <p class="flex items-center gap-2 text-ink"><AnswerMark />Flag origin</p>
    {/if}
    {#if turn.repeats !== null}
      {@const first = turn.repeats}
      <button type="button" class="text-repeat hover:underline" onclick={() => onjump(first)}>
        Same output as turn {first}
      </button>
    {/if}
    <p
      class="ml-auto flex shrink-0 gap-3 text-dim"
      title="At {clock(turn.asked - start)}. Model {duration(seconds(spans.model))}, code {duration(
        seconds(spans.code),
      )}. {compact(turn.input_tokens)} in, {compact(turn.output_tokens)} out."
    >
      {#if harnessEnd !== null && turn.replied !== null && turn.replied > harnessEnd}
        <span>Reply after exit</span>
      {/if}
      <Value text={turnCost(turn, live)} />
      <Value text={duration(seconds(spans.model) + seconds(spans.code))} />
    </p>
  </header>

  <div class="grid grid-cols-1 content-start gap-3 px-4 py-3">
    {#if turn.failure}
      <section aria-label="Model error" class="text-failed">
        <h3 class="text-xs/5 font-medium">Model error</h3>
        <p class="font-mono text-xs wrap-anywhere whitespace-pre-wrap">
          {turn.failure.status}: {detail?.error?.text ?? turn.failure.message}
        </p>
      </section>
    {/if}
    {#if thoughts.length}
      <section aria-label="Reasoning" class="grid max-w-2xl gap-1 wrap-anywhere whitespace-pre-wrap">
        {#each thoughts as { title, text }, index (index)}
          <p class={title && "font-medium text-ink"}>{title ?? text}</p>
        {/each}
      </section>
    {/if}
    {#if pending}
      <div class="h-14 rounded-md border border-line bg-page" aria-hidden="true"></div>
    {/if}
    {#if detail?.compaction}
      {@const { notes, kept } = detail.compaction}
      <section
        aria-label="Context shortened"
        class="overflow-clip rounded-md border border-line bg-page text-xs"
      >
        <h3 class="px-3 pt-2 font-medium text-ink">Context shortened</h3>
        <LongText text={notes.text} lines={notes.lines} cut={cutOf(notes)} strong />
        <p class="px-3 pb-2 text-dim">
          Calls kept: {kept.map(({ call }) => call).join(", ") || "none"}
        </p>
      </section>
    {/if}
    {#each detail?.steps as { call, output }, index (index)}
      <section
        aria-label={call ? `Call of ${call.name}` : "Output"}
        class="overflow-clip rounded-md border border-line bg-page"
      >
        {#if call}
          <h3 class="truncate px-3 pt-2 font-mono text-xs font-medium text-code" title={call.name}>
            {call.name}
          </h3>
          <LongText
            text={call.code.text}
            lines={call.code.lines}
            cut={cutOf(call.code)}
            python={call.language === "python"}
            strong
          />{/if}
        {#if output || call?.name !== contextTool}
          <div class={["bg-output", call && "border-t border-line"]}>
            {#if output?.chars}
              <h3 class="px-3 pt-2 text-xs text-dim">
                {call ? "Output" : "Unmatched output"} · {compact(output.chars)} characters
              </h3>
              <LongText text={output.text} lines={output.lines} cut={cutOf(output)} />
            {:else}
              <p class="px-3 py-1 text-xs text-dim">
                {#if output}
                  No output
                {:else if open}
                  Running for <Value text={duration(seconds(spans.code))} />
                {:else}
                  Output not recorded
                {/if}
              </p>
            {/if}
          </div>
        {/if}
      </section>
    {/each}
    {#if detail && turn.answered}
      {@const lines = lineCount(detail.answer)}
      <section aria-label="Model reply">
        <header class="flex h-6 items-center gap-2 text-xs">
          <h3 class="font-medium text-ink">Model reply</h3>
          {#if lines > 1}<span class="text-dim">{count(lines)} lines</span>{/if}
        </header>
        <div class="overflow-clip rounded-md border border-line bg-page">
          <LongText text={detail.answer} strong />
        </div>
      </section>
    {/if}
    {#if detail?.packages.length}
      <section aria-label="Packages downloaded">
        <h3 class="flex h-7 items-center text-xs font-medium text-ink">Packages downloaded</h3>
        <ol class="overflow-hidden rounded-md border border-line bg-page text-xs">
          {#each detail.packages as { time, file, size }, index (index)}
            <li class="flex h-7 items-center gap-3 border-line px-3 not-first:border-t">
              <span class="w-12 shrink-0 text-right text-dim">
                <Value text={offset(time - turn.asked)} />
              </span>
              <span class="min-w-0 flex-1 truncate font-mono text-text" title={file}>{file}</span>
              <span class="w-16 shrink-0 text-right text-dim">{bytes(size)}</span>
            </li>
          {/each}
        </ol>
      </section>
    {/if}
    {#if current && current.value.chart.bars.length}
      <RequestList
        requests={current.value.requests}
        chart={current.value.chart}
        statuses={current.statuses}
        start={turn.asked}
        {address}
        revision={current.revision}
        page={current.page}
        onpage={(next: RequestPage) => (page = next)}
        loading={current.page !== page && !message}
      />
    {/if}
    {#if message}
      <p class="text-dim">
        {message}
        <button type="button" class="ml-2 text-text underline" onclick={() => retry++}>Retry</button>
      </p>
    {:else if turn.replied === null}
      <p class="text-dim">
        {missingReply(live)}{#if live}, <Value text={duration(seconds(spans.model))} />{/if}
      </p>
    {:else if empty}
      <p class="text-dim">Nothing recorded</p>
    {/if}
  </div>
</section>
