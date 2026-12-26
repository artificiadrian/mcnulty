/** Which tasks a batch shows, in the order of the menu with more filters. */
export const filterNames = [
  "all",
  "failed",
  "reply",
  "stopped",
  "time",
  "over",
  "coverage",
  "server",
  "budget",
  "model",
  "calls",
  "proxy",
  "startup",
  "harness",
  "unsubmitted",
  "mixed",
  "down",
  "error",
  "better",
  "worse",
] as const;
export type Filter = (typeof filterNames)[number];

export function needsBaseline(filter: Filter) {
  return filter === "better" || filter === "worse";
}

export type Direction = "up" | "down";

/** The direction in which each sort starts, which shows the interesting end first. */
export const sorts = {
  result: "down",
  task: "up",
  repeated: "down",
  turns: "down",
  time: "down",
  cost: "down",
  down: "down",
  change: "up",
} as const satisfies Record<string, Direction>;
export type Sort = keyof typeof sorts;
const sortNames = Object.keys(sorts) as Sort[];

/** The turns that the list of a run shows. */
export type Show = "all" | "trouble";

export const panels = ["transcript", "output", "details"] as const;
export const sections = ["results", "errors", "compare", "configuration"] as const;
type Section = (typeof sections)[number];

function defaultSection(against: string | null) {
  return against ? "compare" : "results";
}

/** What the reader chose on a page. The query string holds it, so an address brings all of it back. */
export interface View {
  /** The turn at the top of the transcript. Null means the turn a run opens at, and the newest one while it runs. */
  turn: number | null;
  show: Show;
  panel: (typeof panels)[number] | null;
  section: Section;
  /** A representative task and attempt, so error text never enters the address. */
  issue: string | null;
  against: string | null;
  filter: Filter;
  query: string;
  sort: Sort;
  direction: Direction;
}

const start = { filter: "all", sort: "result", show: "all" } satisfies Partial<View>;

/** The choices that belong to one run. A link to another run or to the batch leaves them out. */
export const noTurn = { turn: null, show: "all", panel: null } satisfies Partial<View>;

function oneOf<T extends string>(names: readonly T[], value: string | null, fallback: T) {
  return names.find((name) => name === value) ?? fallback;
}

function readTurn(text: string | null) {
  return text && /^[1-9]\d*$/.test(text) ? Number(text) : null;
}

function normalize(view: View): View {
  const issue = view.section === "errors" ? view.issue : null;
  if (view.against && view.section === "compare") return { ...view, issue };
  return {
    ...view,
    issue,
    against: view.against || null,
    filter: needsBaseline(view.filter) ? start.filter : view.filter,
    ...(view.sort === "change" && { sort: start.sort, direction: sorts[start.sort] }),
  };
}

export function readSection(params: Pick<URLSearchParams, "get">) {
  const against = params.get("against") || null;
  return { against, section: oneOf(sections, params.get("section"), defaultSection(against)) };
}

export function readView(params: Pick<URLSearchParams, "get">): View {
  const sort = oneOf<Sort>(sortNames, params.get("sort"), start.sort);
  return normalize({
    panel: panels.find((item) => item === params.get("panel")) ?? null,
    turn: readTurn(params.get("turn")),
    show: oneOf<Show>(["all", "trouble"], params.get("show"), start.show),
    ...readSection(params),
    issue: params.get("issue") || null,
    filter: oneOf<Filter>(filterNames, params.get("filter"), start.filter),
    query: params.get("query") ?? "",
    sort,
    direction: oneOf<Direction>(["up", "down"], params.get("direction"), sorts[sort]),
  });
}

/** Scrolling the transcript and editing a filter also update the URL, without opening another view. */
export function changesView(from: URL, to: URL) {
  if (from.pathname !== to.pathname) return true;
  const before = readView(from.searchParams);
  const after = readView(to.searchParams);
  return before.section !== after.section || before.against !== after.against || before.panel !== after.panel;
}

/** The query string of a view, with its question mark. Choices that are the default are left out. */
export function formatView(choices: View): "" | `?${string}` {
  const view = normalize(choices);
  const params = new URLSearchParams();
  if (view.panel) params.set("panel", view.panel);
  if (view.turn) params.set("turn", String(view.turn));
  if (view.show !== start.show) params.set("show", view.show);
  if (view.against) params.set("against", view.against);
  if (view.section !== defaultSection(view.against)) params.set("section", view.section);
  if (view.issue) params.set("issue", view.issue);
  if (view.filter !== start.filter) params.set("filter", view.filter);
  if (view.query) params.set("query", view.query);
  if (view.sort !== start.sort) params.set("sort", view.sort);
  if (view.direction !== sorts[view.sort]) params.set("direction", view.direction);
  return params.size ? `?${params}` : "";
}
