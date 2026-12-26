import type { Definition, Nodes } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfmStrikethroughFromMarkdown } from "mdast-util-gfm-strikethrough";
import { gfmTableFromMarkdown } from "mdast-util-gfm-table";
import { gfmStrikethrough } from "micromark-extension-gfm-strikethrough";
import { gfmTable } from "micromark-extension-gfm-table";
import { costly } from "./cost";

/** What the page can draw of a Markdown text. It holds no HTML and no address that anything loads or opens. */
export type Block =
  | { type: "paragraph"; children: Inline[] }
  | { type: "heading"; level: 3 | 4 | 5 | 6; children: Inline[] }
  | { type: "quote"; children: Block[] }
  | { type: "list"; start: number | null; items: Block[][] }
  | { type: "code"; text: string; python: boolean }
  | { type: "table"; head: Cell[]; rows: Cell[][] }
  | { type: "rule" }
  | Source;

export type Inline =
  | { type: "text"; text: string }
  | { type: "strong"; children: Inline[] }
  | { type: "emphasis"; children: Inline[] }
  | { type: "delete"; children: Inline[] }
  | { type: "code"; text: string }
  /** A link or an image: its label, which can be empty, and where it points. */
  | { type: "link"; children: Inline[]; address: string }
  | { type: "break" }
  | Source;

export type Cell = { align: "left" | "right" | "center" | null; children: Inline[] };

/** A part that stays as it was written, such as HTML. */
type Source = { type: "source"; text: string };

const mostNesting = 12;
/** A short text can point to one definition thousands of times, so only short addresses are repeated. */
const mostRepeated = 200;

const options = {
  extensions: [gfmTable(), gfmStrikethrough()],
  mdastExtensions: [gfmTableFromMarkdown(), gfmStrikethroughFromMarkdown()],
};

/** Null for a text that the parser cannot read, or not in a reasonable time. The page then shows its characters. */
export function parseMarkdown(written: string): Block[] | null {
  // The parser leaves a byte order mark out of its offsets.
  const text = written.replace(/^\uFEFF/, "");
  if (costly(text)) return null;
  try {
    return convert(text);
  } catch {
    return null;
  }
}

function convert(text: string) {
  const root = fromMarkdown(text, options);
  const definitions = new Map<string, Definition>();
  collect(root);

  /** The first definition of a name counts. */
  function collect(node: Nodes) {
    if (node.type === "definition" && !definitions.has(node.identifier))
      definitions.set(node.identifier, node);
    if ("children" in node) node.children.forEach(collect);
  }

  function source(node: Nodes): Source {
    return { type: "source", text: text.slice(node.position?.start.offset, node.position?.end.offset) };
  }

  function blocks(nodes: Nodes[], depth: number) {
    return nodes.map((node) => block(node, depth));
  }

  function block(node: Nodes, depth: number): Block {
    if (depth > mostNesting) return source(node);
    if (node.type === "paragraph") return { type: "paragraph", children: inlines(node.children, depth) };
    if (node.type === "heading")
      return { type: "heading", level: level(node.depth), children: inlines(node.children, depth) };
    if (node.type === "blockquote") return { type: "quote", children: blocks(node.children, depth + 1) };
    if (node.type === "list")
      return {
        type: "list",
        start: node.ordered ? (node.start ?? 1) : null,
        items: node.children.map((item) => blocks(item.children, depth + 1)),
      };
    if (node.type === "code")
      return { type: "code", text: node.value, python: /^(?:py|python3?)$/i.test(node.lang ?? "") };
    if (node.type === "table") {
      const [head = [], ...rows] = node.children.map((row) =>
        row.children.map((cell, column) => ({
          align: node.align?.[column] ?? null,
          children: inlines(cell.children, depth),
        })),
      );
      return { type: "table", head, rows };
    }
    if (node.type === "thematicBreak") return { type: "rule" };
    return source(node);
  }

  function inlines(nodes: Nodes[], depth: number) {
    return nodes.map((node) => inline(node, depth));
  }

  function inline(node: Nodes, depth: number): Inline {
    if (depth > mostNesting) return source(node);
    if (node.type === "text") return { type: "text", text: node.value };
    if (node.type === "strong" || node.type === "emphasis" || node.type === "delete")
      return { type: node.type, children: inlines(node.children, depth + 1) };
    if (node.type === "inlineCode") return { type: "code", text: node.value };
    if (node.type === "break") return { type: "break" };
    if (node.type === "link") {
      const [only] = node.children;
      // A bare address such as <http://a> is its own label.
      const bare = only?.type === "text" && only.value === node.url;
      return {
        type: "link",
        children: bare ? [] : inlines(node.children, depth + 1),
        address: address(node),
      };
    }
    if (node.type === "image") return { type: "link", children: label(node.alt), address: address(node) };
    if (node.type === "linkReference" || node.type === "imageReference") {
      const definition = definitions.get(node.identifier);
      const target = definition && address(definition);
      if (target === undefined || target.length > mostRepeated) return source(node);
      const children = node.type === "linkReference" ? inlines(node.children, depth + 1) : label(node.alt);
      return { type: "link", children, address: target };
    }
    return source(node);
  }

  return blocks(root.children, 0);
}

function level(depth: 1 | 2 | 3 | 4 | 5 | 6) {
  return ([3, 4, 5, 6, 6, 6] as const)[depth - 1] ?? 6;
}

function label(alt: string | null | undefined): Inline[] {
  return alt ? [{ type: "text", text: alt }] : [];
}

/** A title is only seen on hover elsewhere, so it could hide text here. */
function address({ url, title }: { url: string; title?: string | null }) {
  return title ? `${url} "${title}"` : url;
}
