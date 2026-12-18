<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { onMount, tick } from "svelte";
  import type { SvelteSet } from "svelte/reactivity";
  import { paths } from "../../api/client";
  import { duration } from "../../ui/format";
  import type { RunDetail } from "../../api/schema";
  import { foldRepeats, topItem, turnSeconds } from "../timeline";
  import TurnPanel from "./TurnPanel.svelte";

  /** Every turn of a run in one scroll. Stretches of repeated output fold, as in the list beside it. */
  let {
    run,
    name,
    now,
    live,
    start,
    folds,
    following,
    initial,
    onscrolled,
  }: {
    run: RunDetail;
    name: Parameters<typeof paths.turn>[0];
    now: number;
    live: boolean;
    start: number;
    /** The first turns of the stretches that are open. */
    folds: SvelteSet<number>;
    following: boolean | null;
    initial: number;
    /** The turn at the top, and whether the view reached the end. */
    onscrolled: (turn: number, end: boolean) => void;
  } = $props();

  let box = $state<HTMLElement>();

  const parts = $derived(
    foldRepeats(run.timeline.map((turn) => ({ turn }))).map((part) => ({
      ...part,
      last: part.rows.at(-1)?.turn.number ?? part.key,
      open: !part.loop || folds.has(part.key),
    })),
  );

  function toggle(key: number) {
    if (folds.has(key)) folds.delete(key);
    else folds.add(key);
  }

  let content: HTMLElement;
  /** A jump holds its turn at the top while the turns around it load and change height, until the reader acts. */
  let pinned: number | null = null;
  /** When the reader last scrolled or pressed in the transcript. Clicks elsewhere, such as on Follow newest, do not count. */
  let acted = -Infinity;

  function hold() {
    if (pinned !== null) box?.querySelector(`[data-turn="${pinned}"]`)?.scrollIntoView({ block: "start" });
  }

  export async function jump(number: number) {
    const part = parts.find((part) => part.loop && part.key <= number && number <= part.last);
    if (part) folds.add(part.key);
    await tick();
    pinned = number;
    hold();
  }

  function atEnd() {
    return !box || box.scrollHeight - box.scrollTop - box.clientHeight < 30;
  }

  /** True while a smooth scroll to the end runs, which the scroll events of its own frames must not restart. */
  let gliding = false;

  function toEnd(smooth = false) {
    pinned = null;
    if (!box) return;
    const end = box.scrollHeight - box.clientHeight;
    // A smooth scroll to where the view already is never fires scrollend, so it must not start.
    if (end - box.scrollTop < 1) {
      gliding = false;
      return;
    }
    if (!smooth || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      box.scrollTop = end;
      return;
    }
    // Gliding over many turns would load each of them on the way.
    if (end - box.scrollTop > 2 * box.clientHeight) box.scrollTop = end - 2 * box.clientHeight;
    gliding = true;
    box.scrollTo({ top: end, behavior: "smooth" });
  }

  function measure() {
    if (!box) return;
    const edge = box.getBoundingClientRect().top;
    const items = [...box.querySelectorAll<HTMLElement>("[data-turn]")].map((element) => ({
      turn: Number(element.dataset.turn),
      bottom: element.getBoundingClientRect().bottom,
    }));
    return topItem(items, edge + 8)?.turn;
  }

  onMount(() => {
    if (following) toEnd();
    else void jump(initial);
  });

  $effect(() => {
    const target = box;
    if (!target) return;
    let frame = 0;
    const handle = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        // Turns that load change the height, and the browser scrolls to keep its place. Only the reader leaves the end.
        if (gliding) return;
        if (following && performance.now() - acted > 1000 && !atEnd()) {
          toEnd(true);
          return;
        }
        const top = pinned ?? measure();
        if (top) onscrolled(top, atEnd());
      });
    };
    const unpin = () => {
      pinned = null;
      gliding = false;
      acted = performance.now();
    };
    const landed = () => {
      gliding = false;
      handle();
    };
    // Turns that load or render grow the transcript without a scroll event.
    const grown = () => {
      if (following && performance.now() - acted > 1000) toEnd(true);
      else hold();
    };
    const inputs = ["wheel", "touchstart", "keydown", "pointerdown"] as const;
    const resized = new ResizeObserver(grown);
    resized.observe(content);
    target.addEventListener("scroll", handle, { passive: true });
    target.addEventListener("scrollend", landed);
    for (const input of inputs) target.addEventListener(input, unpin, { passive: true, capture: true });
    return () => {
      resized.disconnect();
      target.removeEventListener("scroll", handle);
      target.removeEventListener("scrollend", landed);
      for (const input of inputs) target.removeEventListener(input, unpin, { capture: true });
      cancelAnimationFrame(frame);
    };
  });

  // While following, each new turn and request brings the end into view.
  $effect(() => {
    void [run.timeline.length, run.timeline.at(-1)?.requests.length];
    if (following) void tick().then(() => toEnd(true));
  });
</script>

<!-- Turns stand apart on the page colour. -->
<div bind:this={box} class="min-h-0 flex-1 scroll-stable overflow-y-auto bg-page">
  <div bind:this={content} class="min-h-full border-r border-line">
    {#each parts as part (part.key)}
      {#if part.loop}
        <button
          type="button"
          aria-expanded={part.open}
          data-turn={part.open ? undefined : part.key}
          onclick={() => toggle(part.key)}
          class="mb-2 flex h-9 w-full items-center gap-2 border-y border-line bg-repeat/12 px-4 text-left text-xs -outline-offset-2 hover:bg-repeat/20"
        >
          <ChevronRight class={["size-4 shrink-0 text-repeat", part.open && "rotate-90"]} />
          <span class="min-w-0 flex-1 truncate">
            <span class="text-ink">Turns {part.key} to {part.last}</span> repeated output
          </span>
          <span class="shrink-0 text-dim">{part.rows.length} turns</span>
          <span class="min-w-11 shrink-0 text-right text-dim">
            {duration(
              part.rows.reduce(
                (sum, { turn }) => sum + turnSeconds(turn, live ? now : (turn.replied ?? turn.asked)),
                0,
              ),
            )}
          </span>
        </button>
      {/if}
      {#if part.open}
        {#each part.rows as { turn } (turn.number)}
          <TurnPanel
            {turn}
            address={paths.turn(name, turn.number)}
            root={box ?? null}
            {start}
            {now}
            {live}
            answer={run.has_flag && turn.number === run.answer_turn}
            onjump={(number: number) => void jump(number)}
          />
        {/each}
      {/if}
    {/each}
  </div>
</div>
