import { type Block, type Inline, parseMarkdown } from "./parse";

/** More than any row shows. */
const longest = 500;

/**
 * One line of Markdown without its marks, for a title that must stay one line. A link leaves its label. Pass only
 * Markdown: code such as `a*b*c` would lose characters.
 */
export function plainLine(line: string) {
  const start = line.length > longest ? `${line.slice(0, longest)}…` : line;
  // Most lines have no marks, and a list of turns asks for each of its rows.
  if (!/[\\`*_~[\]<&#>|]|^\s*(?:[-+]|\d+[.)])\s/.test(start)) return start.trim();
  const text = parseMarkdown(start)?.map(blockText).join(" ").replace(/\s+/g, " ").trim();
  return text || start.trim();
}

function blockText(block: Block): string {
  switch (block.type) {
    case "paragraph":
    case "heading":
      return inlineText(block.children);
    case "quote":
      return block.children.map(blockText).join(" ");
    case "list": {
      const { start, items } = block;
      return items
        .map((item, index) => `${start === null ? "" : `${start + index}. `}${item.map(blockText).join(" ")}`)
        .join(" ");
    }
    case "table":
      return [block.head, ...block.rows]
        .flat()
        .map((cell) => inlineText(cell.children))
        .join(" ");
    case "code":
    case "source":
      return block.text;
    case "rule":
      return "";
  }
}

function inlineText(nodes: Inline[]): string {
  return nodes
    .map((node) => {
      switch (node.type) {
        case "text":
        case "code":
        case "source":
          return node.text;
        case "break":
          return " ";
        case "link":
          return inlineText(node.children) || node.address;
        case "strong":
        case "emphasis":
        case "delete":
          return inlineText(node.children);
      }
    })
    .join("");
}
