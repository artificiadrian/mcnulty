<script lang="ts">
  import { isHttpError } from "@sveltejs/kit";
  import { askTurn } from "../api";
  import { clock, compact, duration, money } from "../format";
  import type { Turn, TurnDetail } from "../schema";
  import { seconds, turnSpans } from "../timeline";
  import AnswerMark from "./AnswerMark.svelte";
  import LongText from "./LongText.svelte";
  import RequestList from "./RequestList.svelte";
  import TextBlock from "./TextBlock.svelte";

  /** One turn of the transcript. Its calls, outputs and requests load once it comes near the view. */
  let {
    turn,
    address,
    root,
    start,
    now,
    live,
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
    /** Whether the flag first appeared in this turn. */
    answer: boolean;
    onjump: (turn: number) => void;
  } = $props();

  let near = $state(false);
  let result = $state.raw<TurnDetail | string | null>(null);
  const detail = $derived(typeof result === "string" ? null : result);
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

  // An earlier turn can receive a reply or tool output after the next turn starts.
  const { replied, ended, first_line: firstLine, answered, output_count: outputs } = $derived(turn);
  const requestCount = $derived(turn.requests.length);
  $effect(() => {
    if (!near) return;
    void [retry, replied, ended, firstLine, answered, outputs, requestCount];
    let gone = false;
    askTurn(fetch, address).then(
      (data) => {
        if (!gone) result = data;
      },
      (error: unknown) => {
        if (!gone && !detail) result = isHttpError(error, 404) ? "Turn not found" : "Turn unavailable";
      },
    );
    return () => {
      gone = true;
    };
  });

  const open = $derived(live && turn.ended === null);

  function cutOf({ text, chars }: { text: string; chars: number }) {
    return chars > text.length ? `${compact(text.length)} of ${compact(chars)} characters` : undefined;
  }
  const spans = $derived(turnSpans(turn, open ? now : (turn.replied ?? turn.asked)));
  /** Models start a summary with a title in two pairs of asterisks. */
  const thoughts = $derived(
    turn.thought
      .split(/\n\s*\n/)
      .map((part) => part.trim())
      .filter(Boolean)
      .map((text) => ({ title: /^\*\*(.+)\*\*$/.exec(text)?.[1], text })),
  );
  // Outputs come in the order of their calls.
  const steps = $derived(
    detail
      ? Array.from({ length: Math.max(detail.calls.length, detail.outputs.length) }, (_, index) => ({
          call: detail?.calls[index],
          output: detail?.outputs[index],
        }))
      : [],
  );
  const pending = $derived(result === null && (firstLine !== "" || answered));
  const empty = $derived(
    detail !== null &&
      !turn.thought &&
      !detail.answer &&
      !turn.failure &&
      !steps.length &&
      !detail.requests.length,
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
      <p class="flex items-center gap-2 text-ink"><AnswerMark />Flag first seen here</p>
    {/if}
    {#if turn.repeats !== null}
      {@const first = turn.repeats}
      <button type="button" class="text-repeat hover:underline" onclick={() => onjump(first)}>
        Same output as turn {first}
      </button>
    {/if}
    <p
      class="ml-auto text-dim"
      title="At {clock(turn.asked - start)}. Model {duration(seconds(spans.model))}, code {duration(
        seconds(spans.code),
      )}. {money(turn.usd)}, {compact(turn.input_tokens)} in, {compact(turn.output_tokens)} out."
    >
      {duration(seconds(spans.model) + seconds(spans.code))}
    </p>
  </header>

  <div class="grid grid-cols-1 content-start gap-3 px-4 py-3">
    {#if turn.failure}
      <section aria-label="Model error" class="text-failed">
        <h3 class="text-xs/5 font-medium">Model error</h3>
        <p class="font-mono text-xs wrap-anywhere whitespace-pre-wrap">{turn.failure}</p>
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
    {#each steps as { call, output }, index (index)}
      <section
        aria-label={call ? `Call of ${call.name}` : "Output"}
        class="overflow-clip rounded-md border border-line bg-page"
      >
        {#if call}<LongText
            text={call.text}
            lines={call.lines}
            cut={cutOf(call)}
            python={/python/i.test(call.name)}
            strong
          />{/if}
        <div class={["bg-output", call && "border-t border-line"]}>
          {#if output?.chars}
            <LongText text={output.text} lines={output.lines} cut={cutOf(output)} />
          {:else}
            <p class="px-3 py-1 text-xs text-dim">
              {#if output}
                No output
              {:else if open}
                Running for {duration(seconds(spans.code))}
              {:else}
                Output not recorded
              {/if}
            </p>
          {/if}
        </div>
      </section>
    {/each}
    {#if detail?.answer}<TextBlock label="Final reply" text={detail.answer} strong />{/if}
    {#if detail?.requests.length}<RequestList requests={detail.requests} start={turn.asked} {address} />{/if}
    {#if typeof result === "string"}
      <p class="text-dim">
        {result}
        <button type="button" class="ml-2 text-text underline" onclick={() => retry++}>Retry</button>
      </p>
    {:else if open && replied === null && !turn.failure}
      <p class="text-dim">Waiting for the model, {duration(seconds(spans.model))}</p>
    {:else if empty}
      <p class="text-dim">Nothing recorded</p>
    {/if}
  </div>
</section>
