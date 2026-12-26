import { onDestroy, untrack } from "svelte";
import { SvelteSet } from "svelte/reactivity";
import { beforeNavigate } from "$app/navigation";
import { navigating } from "$app/state";
import type { RunDetail } from "#lib/api/schema.ts";
import { here, setView } from "#lib/navigation/here.svelte.ts";
import { firstTurn } from "./turns";

/** What the place reads from the page, through getters so that it stays current. */
interface Source {
  readonly run: RunDetail;
  /** The address of the run. The run itself changes with each answer, which must not move the reader. */
  readonly key: string;
  /** Whether the transcript follows the newest turn, or null for a finished run. */
  readonly following: boolean | null;
}

/** Where the reader is in a run. Create it once per page, outside any `{#key}`, so its timer cannot outlive a run. */
export class Place {
  /** The transcript on the page, for jumps. */
  transcript: { jump: (turn: number) => Promise<void> } | null | undefined;

  readonly #source: Source;
  /** Derived, so that a new answer with the same address resets nothing. */
  readonly #key = $derived.by(() => this.#source.key);

  /** The first turns of the folded stretches that the reader opened, shared by the list and the transcript. */
  readonly folds = $derived.by(() => {
    void this.#key;
    return new SvelteSet<number>();
  });

  /** The turn at the top of the transcript. Each run starts at the turn in the address, or where it opens. */
  #current = $derived.by(() => {
    void this.#key;
    return untrack(() => {
      const { run } = this.#source;
      return here.view.turn ? Math.min(here.view.turn, run.turns) : firstTurn(run);
    });
  });

  #timer: ReturnType<typeof setTimeout> | undefined;

  constructor(source: Source) {
    this.#source = source;
    beforeNavigate(() => clearTimeout(this.#timer));
    onDestroy(() => clearTimeout(this.#timer));
  }

  get current() {
    return this.#current;
  }

  /** Open the transcript at a turn. */
  jump = (turn: number) => {
    clearTimeout(this.#timer);
    this.#current = turn;
    void this.transcript?.jump(turn);
    void setView({ turn, panel: null });
  };

  /** The address follows the reader, a moment after the scrolling stops. */
  scrolled = (top: number, end: boolean) => {
    clearTimeout(this.#timer);
    this.#current = top;
    if (this.#source.following && end) return;
    const key = this.#key;
    this.#timer = setTimeout(() => {
      // The reader can still scroll while another page loads, and saving the turn would cancel that.
      if (!navigating.to && key === this.#key && here.view.turn !== top) void setView({ turn: top });
    }, 300);
  };

  /** Follow the newest turn, or stay at the current one. */
  follow = (follow: boolean) => {
    // A place saved from scrolling just before must not turn following off again.
    clearTimeout(this.#timer);
    void setView({ turn: follow ? null : this.#current });
  };
}
