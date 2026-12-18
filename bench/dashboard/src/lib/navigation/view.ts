import {
  type Direction,
  type Filter,
  filterNames,
  needsBaseline,
  type Sort,
  sortNames,
  sorts,
} from "../batch/tasks";

/** The turns that the list of a run shows. */
export type Show = "all" | "trouble";

/** What the reader chose on a page. The query string holds it, so an address brings all of it back. */
export interface View {
  /** The turn at the top of the transcript. Null means the turn a run opens at, and the newest one while it runs. */
  turn: number | null;
  show: Show;
  against: string | null;
  filter: Filter;
  query: string;
  sort: Sort;
  direction: Direction;
}

const start = { filter: "all", sort: "result", show: "all" } satisfies Partial<View>;

/** The choices that belong to one run. A link to another run or to the batch leaves them out. */
export const noTurn = { turn: null, show: "all" } satisfies Partial<View>;

function oneOf<T extends string>(names: T[], value: string | null, fallback: T) {
  return names.find((name) => name === value) ?? fallback;
}

export function readTurn(text: string | null) {
  return text && /^[1-9]\d*$/.test(text) ? Number(text) : null;
}

function normalize(view: View): View {
  if (view.against) return view;
  return {
    ...view,
    against: null,
    filter: needsBaseline(view.filter) ? start.filter : view.filter,
    ...(view.sort === "change" && { sort: start.sort, direction: sorts[start.sort].first }),
  };
}

export function readView(params: Pick<URLSearchParams, "get">, compared = true): View {
  const sort = oneOf<Sort>(sortNames, params.get("sort"), start.sort);
  return normalize({
    turn: readTurn(params.get("turn")),
    show: oneOf<Show>(["all", "trouble"], params.get("show"), start.show),
    against: compared ? params.get("against") : null,
    filter: oneOf<Filter>(filterNames, params.get("filter"), start.filter),
    query: params.get("query") ?? "",
    sort,
    direction: oneOf<Direction>(["up", "down"], params.get("direction"), sorts[sort].first),
  });
}

/** The query string of a view, with its question mark. Choices that are the default are left out. */
export function formatView(choices: View): "" | `?${string}` {
  const view = normalize(choices);
  const params = new URLSearchParams();
  if (view.turn) params.set("turn", String(view.turn));
  if (view.show !== start.show) params.set("show", view.show);
  if (view.against) params.set("against", view.against);
  if (view.filter !== start.filter) params.set("filter", view.filter);
  if (view.query) params.set("query", view.query);
  if (view.sort !== start.sort) params.set("sort", view.sort);
  if (view.direction !== sorts[view.sort].first) params.set("direction", view.direction);
  return params.size ? `?${params}` : "";
}
