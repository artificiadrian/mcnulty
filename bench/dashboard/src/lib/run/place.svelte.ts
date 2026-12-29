import { onDestroy, untrack } from "svelte";
import { SvelteSet } from "svelte/reactivity";
import { beforeNavigate } from "$app/navigation";
import { navigating } from "$app/state";
import type { Hit, RunDetail } from "#lib/api/schema.ts";
import { here, setView } from "#lib/navigation/here.svelte.ts";
import { firstTurn } from "./turns";

/** What the place reads from the page, through getters so that it stays current. */
interface Source {
  readonly run: RunDetail;
  /** The address of the run. The run itself changes with each answer, which must not move the reader. */
  readonly key: string;
  /** Whether the run can still get new turns. */
  readonly unfinished: boolean;
}

/** Where the reader is in a run. Create it once per page, outside any `{#key}`, so its timer cannot outlive a run. */
export class Place {
  /** The transcript on the page, for jumps. */
  transcript:
    | { jump: (turn: number) => Promise<void>; open: (hit: Hit, text: string) => Promise<void> }
    | null
    | undefined;

  readonly #source: Source;
  /** Derived, so that a new answer with the same address resets nothing. */
  readonly #key = $derived.by(() => this.#source.key);

  /** The first turns of the folded stretches that the reader opened, shared by the list and the transcript. */
  readonly folds = $derived.by(() => {
    void this.#key;
    return new SvelteSet<number>();
  });

  /** The turn at the top of the transcript. Each run starts at the turn in the address, or where it opens. */
  #top = $derived.by(() => {
    void this.#key;
    return untrack(() => {
      const { run } = this.#source;
      return here.view.turn ? Math.min(here.view.turn, run.turns) : firstTurn(run);
    });
  });

  /** The turn that the address names. */
  readonly #saved = $derived(here.view.turn);

  /** Set at once by what the reader does, because the address follows only when its navigation ends. */
  #follows = $derived.by(() => {
    void this.#key;
    return this.#saved === null;
  });

  /**
   * The turn that the reader is at: the newest while following, else the one at the top of the transcript. Derived, so
   * that a new answer without a new turn does not move the list.
   */
  readonly current = $derived.by(() => (this.following ? this.#source.run.turns : this.#top));

  #timer: ReturnType<typeof setTimeout> | undefined;

  constructor(source: Source) {
    this.#source = source;
    beforeNavigate(() => clearTimeout(this.#timer));
    onDestroy(() => clearTimeout(this.#timer));
  }

  /** Whether the transcript follows the newest turn, until the reader leaves it. Null for a finished run. */
  get following() {
    return this.#source.unfinished ? this.#follows : null;
  }

  /** Open the transcript at a turn. */
  jump = (turn: number) => {
    this.#leave(turn);
    void this.transcript?.jump(turn);
  };

  /** Open the transcript at what a search for `text` found. */
  open = (hit: Hit, text: string) => {
    this.#leave(hit.turn);
    void this.transcript?.open(hit, text);
  };

  #leave(turn: number) {
    clearTimeout(this.#timer);
    this.#top = turn;
    this.#follows = false;
    void setView({ turn, panel: null });
  }

  /** The address follows the reader, a moment after the scrolling stops. */
  scrolled = (top: number, end: boolean) => {
    clearTimeout(this.#timer);
    this.#top = top;
    if (this.following && end) return;
    const key = this.#key;
    this.#timer = setTimeout(() => {
      if (key !== this.#key) return;
      this.#follows = false;
      // The reader can still scroll while another page loads, and saving the turn would cancel that.
      if (!navigating.to && this.#saved !== top) void setView({ turn: top });
    }, 300);
  };

  /** Follow the newest turn, or stay at the one at the top. */
  follow = (follow: boolean) => {
    // A place saved from scrolling just before must not turn following off again.
    clearTimeout(this.#timer);
    this.#follows = follow;
    void setView({ turn: follow ? null : this.#top });
  };
}
