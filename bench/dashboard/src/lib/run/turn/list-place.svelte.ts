import { type Part, partRows } from "#lib/api/client.ts";

/** Which part of a turn's requests or callbacks a list shows, and which row is open. */
export class ListPlace {
  part = $state.raw<Part>({ first: 0 });
  /** A row on another part is known only by its position until that part arrives. */
  #picked = $state.raw<{ id: number } | { index: number } | null>(null);

  /** `at` is the id of the row to start at. */
  constructor(at?: number) {
    if (at === undefined) return;
    this.part = { at };
    this.#picked = { id: at };
  }

  isOpen = (id: number, index: number) => {
    if (!this.#picked) return false;
    return "id" in this.#picked ? this.#picked.id === id : this.#picked.index === index;
  };

  toggle = (id: number, index: number) => {
    this.#picked = this.isOpen(id, index) ? null : { id };
  };

  /** Opens the row at a position of the whole list. */
  pick = (index: number) => {
    this.part = { first: Math.floor(index / partRows) * partRows };
    this.#picked = { index };
  };
}
