/** Containers inside each other on one line, such as `> > - `. */
const mostDepth = 32;
/** Quotes, list items and heading underlines in one text. */
const mostBlocks = 3000;
/** Pairs of marks and of lines that the parser may have to compare. It handles about 10 million per second. */
const mostPairs = 4_000_000;

const containers = /^(?:[ \t]*(?:>|(?:[-+*]|\d{1,9}[.)])(?=[ \t]|$)))+|^[ \t]*(?:=+|-+)[ \t]*$/gm;

/**
 * Whether a text could keep the Markdown parser busy for longer than about a second. The parser's time grows
 * with the square of the marks in one paragraph, of the lines that continue a quote or list, and of the blocks
 * counted here, and faster still with the nesting, so 100,000 characters made for it could freeze the page for minutes.
 */
export function costly(text: string) {
  let pairs = 0;
  let blocks = 0;
  // Marks never pair across an empty line.
  for (const part of text.replace(/\r\n?/g, "\n").split(/\n[ \t]*\n/)) {
    let depth = 0;
    for (const [line] of part.matchAll(containers)) {
      const found = line.match(/>|[-+*](?=[ \t]|$)|\d+|=+/g)?.length ?? 0;
      depth = Math.max(depth, found);
      blocks += found;
    }
    const lines = part.split("\n").length;
    const marks = part.match(/\*+|_+|~+|`+|[<[\]]/g)?.length ?? 0;
    pairs += marks ** 2 + lines ** 2 / (depth ? 1 : 10);
    if (depth > mostDepth || blocks > mostBlocks || pairs > mostPairs) return true;
  }
  return false;
}
