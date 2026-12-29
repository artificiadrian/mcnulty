<script lang="ts">
  import { onMount, tick, untrack } from "svelte";
  import type { SvelteSet } from "svelte/reactivity";
  import { paths } from "#lib/api/client.ts";
  import type { RunDetail } from "#lib/api/schema.ts";
  import { compactions } from "#lib/run/compactions.ts";
  import { toggleFold, type TurnGroup } from "#lib/run/turns.ts";
  import { topItem } from "./top";
  import RepeatedTurns from "#lib/run/RepeatedTurns.svelte";
  import Gaps from "#lib/run/gaps/Gaps.svelte";
  import Turn from "#lib/run/turn/Turn.svelte";
  import Scroller from "#lib/ui/Scroller.svelte";

  /** Every turn of a run in one scroll. Stretches of repeated output fold, as in the list beside it. */
  let {
    run,
    groups,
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
    groups: TurnGroup[];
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

  const compacted = $derived(new Map(compactions(run.timeline).map((facts) => [facts.turn, facts])));

  let box = $state<HTMLElement>();
  let content = $state<HTMLElement>();
  /** A jump holds its turn at the top while the turns around it load and change height, until the reader acts. */
  let pinned: number | null = null;
  /** When the reader last scrolled or pressed in the transcript. Clicks elsewhere, such as on Follow newest, do not count. */
  let acted = -Infinity;

  function hold() {
    if (pinned !== null) box?.querySelector(`[data-turn="${pinned}"]`)?.scrollIntoView({ block: "start" });
  }

  export async function jump(number: number) {
    const part = groups.find((part) => part.loop && part.first <= number && number <= part.last);
    if (part) folds.add(part.first);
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
    if (!target || !content) return;
    let frame = 0;
    const handle = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        // Turns that load change the height, and the browser scrolls to keep its place. Only the reader leaves the end.
        if (gliding) return;
        if (following && performance.now() - acted > 1000) {
          // Its scroll can also end a pixel short of the end, which needs no glide.
          toEnd(!atEnd());
          if (gliding) return;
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

  let followed = false;

  // While following, each new turn, request and callback brings the end into view, and so does the end of the run.
  $effect(() => {
    void [run.timeline.length, run.requests, run.callbacks];
    // Turning it on is the reader's latest act, so what they scrolled before must not turn it off again.
    if (following && !followed) acted = -Infinity;
    if (following) void tick().then(() => toEnd(true));
    else if (followed && following === null) void jump(untrack(() => run.turns));
    followed = following === true;
  });
</script>

<Scroller bind:box bind:content>
  {#each groups as part (part.first)}
    {@const open = !part.loop || folds.has(part.first)}
    {#if part.loop}
      <RepeatedTurns
        inside="transcript"
        group={part}
        {open}
        now={live ? now : null}
        marker={open ? undefined : part.first}
        onclick={() => toggleFold(folds, part.first)}
      />
    {/if}
    {#if open}
      {#each part.turns as turn (turn.number)}
        <Turn
          {turn}
          address={paths.turn(name, turn.number)}
          root={box ?? null}
          {start}
          {now}
          {live}
          harnessEnd={run.harness_ended}
          flag={run.has_flag && turn.number === run.observation?.turn}
          compacted={compacted.get(turn.number)}
          onjump={(number: number) => void jump(number)}
        />
      {/each}
    {/if}
  {/each}
  {#if run.unplaced_gaps.length}<div class="px-4 pb-3"><Gaps gaps={run.unplaced_gaps} /></div>{/if}
</Scroller>
