import type { Run } from "#lib/api/schema.ts";

/** The attempt that the tooltip describes and where it points. `link` is set when the keyboard brought it there. */
export interface Pointer {
  task: string;
  attempt: number;
  x: number;
  y: number;
  link?: HTMLElement;
}

export function atLink(link: HTMLElement, { task, attempt }: Pick<Run, "task" | "attempt">): Pointer {
  const { left, bottom } = link.getBoundingClientRect();
  return { task, attempt, x: left, y: bottom, link };
}
