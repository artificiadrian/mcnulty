import { SvelteMap } from "svelte/reactivity";
import { hiddenGroups, rowKey, type Row } from "./groups";

/**
 * Which groups of a turn are open. In a live turn, groups join a row with many answers once there are many. An
 * opened one stays open there, and so does its new row.
 */
export class OpenedGroups {
  readonly #rows: () => Row[];
  readonly #opened = new SvelteMap<string, Row>();
  readonly #hidden = $derived.by(() => hiddenGroups(this.#rows(), this.#opened.values()));

  /** `rows` returns all rows of the turn, also those that a filter leaves out. */
  constructor(rows: () => Row[]) {
    this.#rows = rows;
  }

  has = (row: Row) => this.#opened.has(rowKey(row)) || this.#hidden.has(rowKey(row));

  toggle = (row: Row) => {
    const key = rowKey(row);
    if (!this.has(row)) {
      this.#opened.set(key, row);
      return;
    }
    for (const inside of this.#hidden.get(key) ?? []) this.#opened.delete(inside);
    this.#opened.delete(key);
  };
}
