import { untrack } from "svelte";
import { here } from "#lib/navigation/here.svelte.ts";
import { arrange, pickTasks, stableOrder, type Task } from "./tasks";

interface Source {
  readonly tasks: Task[];
  readonly batch: string;
  readonly against: string | null;
  /** The baseline has no data, so nothing is compared. */
  readonly missing: boolean;
}

/**
 * The rows of the task table. New results must not move rows under the reader, so only the reader's own choices and
 * another batch or baseline arrange them again.
 */
export class TaskOrder {
  readonly #source: Source;
  // Each answer brings new objects. These change only with their own value, so an answer alone arranges nothing.
  readonly #batch = $derived.by(() => this.#source.batch);
  readonly #against = $derived.by(() => this.#source.against);
  readonly #missing = $derived.by(() => this.#source.missing);
  readonly #filter = $derived(here.view.filter);
  readonly #query = $derived(here.view.query);
  readonly #sort = $derived(here.view.sort);
  readonly #direction = $derived(here.view.direction);
  readonly #view = $derived({
    filter: this.#filter,
    query: this.#query,
    sort: this.#sort,
    direction: this.#direction,
  });
  #updates = $state(0);

  readonly #proposed = $derived.by(() => arrange(this.#source.tasks, this.#view));
  #shown = $derived.by(() => {
    void [this.#batch, this.#against, this.#missing, this.#view, this.#updates];
    return untrack(() => this.#proposed);
  });

  readonly rows = $derived.by(() => pickTasks(this.#source.tasks, this.#shown));
  /** New results would put the rows in another order. */
  readonly stale = $derived(this.#shown.some((id, i) => id !== this.#proposed[i]));

  constructor(source: Source) {
    this.#source = source;
    // After the page is drawn would be too late, because removed tasks would show for a frame.
    $effect.pre(() => {
      const next = this.#proposed;
      const displayed = untrack(() => this.#shown);
      if (displayed !== next) this.#shown = stableOrder(displayed, next);
    });
  }

  /** Arrange the rows by the newest results. */
  update() {
    this.#updates += 1;
  }
}
