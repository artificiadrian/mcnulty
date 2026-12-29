import type { Hit } from "#lib/api/schema.ts";

/** A place that a search found. The part of the turn that holds it opens and calls `reveal` with its element. */
export interface Found extends Pick<Hit, "turn" | "place" | "id"> {
  /** Attach to the element with the text. It marks the text once that has loaded. */
  reveal: (element: HTMLElement) => () => void;
}

/** What the transcript scrolls to: the text, or the element around it. */
export type Spot = Range | HTMLElement;

interface Point {
  /** Which of the texts. */
  text: number;
  offset: number;
}

/** Where `sought` first stands in the joined `texts`, whatever its case. */
export function findText(texts: string[], sought: string): { start: Point; end: Point } | null {
  const match = new RegExp(sought.replace(/[\\^$.*+?()[\]{}|/-]/g, "\\$&"), "i").exec(texts.join(""));
  if (!match?.[0]) return null;
  const [first, last] = [match.index, match.index + match[0].length - 1];
  let from = 0;
  let start: Point | undefined;
  for (const [text, { length }] of texts.entries()) {
    if (!start && first < from + length) start = { text, offset: first - from };
    if (start && last < from + length) return { start, end: { text, offset: last - from + 1 } };
    from += length;
  }
  return null;
}

function findRange(element: HTMLElement, sought: string) {
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walker.nextNode()) nodes.push(walker.currentNode as Text);
  const found = findText(
    nodes.map((node) => node.data),
    sought,
  );
  const [start, end] = [found && nodes[found.start.text], found && nodes[found.end.text]];
  if (!found || !start || !end) return null;
  const range = document.createRange();
  range.setStart(start, found.start.offset);
  range.setEnd(end, found.end.offset);
  return range;
}

/** The name of the mark in `app.css`. */
const mark = "found";

/**
 * Follows a hit until its text shows. `onspot` first gets the element and then the text. Some texts never show as
 * they were found: Markdown hides its marks, and JSON is laid out anew.
 */
export function follow({ turn, place, id }: Hit, sought: string, onspot: (found: Found, spot: Spot) => void) {
  const found: Found = {
    turn,
    place,
    id,
    reveal: (element) => {
      const look = () => {
        const range = findRange(element, sought);
        if (!range) return;
        observer.disconnect();
        CSS.highlights.set(mark, new Highlight(range));
        onspot(found, range);
      };
      const observer = new MutationObserver(look);
      observer.observe(element, { childList: true, characterData: true, subtree: true });
      CSS.highlights.delete(mark);
      onspot(found, element);
      look();
      return () => observer.disconnect();
    },
  };
  return found;
}
