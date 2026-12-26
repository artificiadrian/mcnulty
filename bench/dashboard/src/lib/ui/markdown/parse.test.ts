import { describe, expect, test } from "vitest";
import { type Block, type Inline, parseMarkdown } from "./parse";
import { plainLine } from "./plain";

const text = (text: string): Inline => ({ type: "text", text });
const paragraph = (...children: Inline[]): Block => ({ type: "paragraph", children });
const source = (text: string) => ({ type: "source", text }) as const;

describe("parsing", () => {
  test("headings start at level 3", () => {
    expect(parseMarkdown("# a\n###### b")).toEqual([
      { type: "heading", level: 3, children: [text("a")] },
      { type: "heading", level: 6, children: [text("b")] },
    ]);
  });

  test("marks, lists, code and quotes", () => {
    expect(parseMarkdown("**a** ~~b~~ `c`")).toEqual([
      paragraph(
        { type: "strong", children: [text("a")] },
        text(" "),
        { type: "delete", children: [text("b")] },
        text(" "),
        { type: "code", text: "c" },
      ),
    ]);
    expect(parseMarkdown("3. a\n4. b")).toEqual([
      { type: "list", start: 3, items: [[paragraph(text("a"))], [paragraph(text("b"))]] },
    ]);
    expect(parseMarkdown("> a")).toEqual([{ type: "quote", children: [paragraph(text("a"))] }]);
    expect(parseMarkdown("```python\nx = 1\n```")).toEqual([{ type: "code", text: "x = 1", python: true }]);
  });

  test("table cells keep their column's side", () => {
    expect(parseMarkdown("|a|b|\n|-|-:|\n|1|2|")).toEqual([
      {
        type: "table",
        head: [
          { align: null, children: [text("a")] },
          { align: "right", children: [text("b")] },
        ],
        rows: [
          [
            { align: null, children: [text("1")] },
            { align: "right", children: [text("2")] },
          ],
        ],
      },
    ]);
  });

  test("references resolve, and their definition stays visible", () => {
    expect(parseMarkdown("[a][x] ![p][x] [b][y]\n\n[x]: http://h 'T'")).toEqual([
      paragraph(
        { type: "link", children: [text("a")], address: 'http://h "T"' },
        text(" "),
        { type: "link", children: [text("p")], address: 'http://h "T"' },
        text(" [b][y]"),
      ),
      source("[x]: http://h 'T'"),
    ]);
  });
});

describe("hostile text", () => {
  test("HTML stays text", () => {
    expect(parseMarkdown('<script>alert("x")</script>')).toEqual([source('<script>alert("x")</script>')]);
    expect(parseMarkdown("a <img src=x onerror=alert(1)>")).toEqual([
      paragraph(text("a "), source("<img src=x onerror=alert(1)>")),
    ]);
  });

  test("source keeps its place after a byte order mark, tabs and Windows line ends", () => {
    expect(parseMarkdown("\uFEFF-\ta\r\n\r\n<p>x</p>\r\n")?.at(-1)).toEqual(source("<p>x</p>"));
  });

  test("links and images are only a label and an address", () => {
    expect(parseMarkdown("[a](javascript:alert(1))![b](https://e.com/p.png)![](//e)")).toEqual([
      paragraph(
        { type: "link", children: [text("a")], address: "javascript:alert(1)" },
        { type: "link", children: [text("b")], address: "https://e.com/p.png" },
        { type: "link", children: [], address: "//e" },
      ),
    ]);
  });

  test("a bare address shows once", () => {
    expect(parseMarkdown("<http://h/a>")).toEqual([
      paragraph({ type: "link", children: [], address: "http://h/a" }),
    ]);
  });

  test("entities become characters, never tags", () => {
    expect(parseMarkdown("&lt;script&gt; &copy; &#x26; &nope;")).toEqual([
      paragraph(text("<script> © & &nope;")),
    ]);
  });

  test("an unclosed fence is code and a broken table is text", () => {
    expect(parseMarkdown("```\na\n**b**")).toEqual([{ type: "code", text: "a\n**b**", python: false }]);
    expect(parseMarkdown("|a|b|\n|-|\n|1|")).toEqual([paragraph(text("|a|b|\n|-|\n|1|"))]);
  });

  test("a long address is not repeated for each reference", () => {
    const blocks = parseMarkdown(`${"[a] ".repeat(1000)}\n\n[a]: /${"u".repeat(50_000)}`);
    expect(JSON.stringify(blocks).length).toBeLessThan(150_000);
  });

  test("deep nesting ends as source", () => {
    const nested = Array.from({ length: 30 }, (_, depth) => `${"  ".repeat(depth)}- a`).join("\n");
    const depth = (value: unknown): number =>
      typeof value === "object" && value !== null ? 1 + Math.max(0, ...Object.values(value).map(depth)) : 0;
    expect(depth(parseMarkdown(nested))).toBeLessThan(70);
    expect(JSON.stringify(parseMarkdown(nested))).toContain('"type":"source","text":"- a\\n');
    expect(depth(parseMarkdown("**a ".repeat(500) + " b**".repeat(500)))).toBeLessThan(70);
  });

  const size = 100_000;
  const fill = (part: string) => part.repeat(Math.ceil(size / part.length)).slice(0, size);
  test.each([
    ["quotes", fill(">")],
    ["quotes with spaces", fill("> ")],
    ["lists", fill("- ")],
    ["numbered lists", fill("1. ")],
    ["quoted lists", fill("> - ")],
    ["lines after a quote", ">".repeat(30) + fill("a\n")],
    ["lines after a list item", `1. a\n${fill("a(\n")}`],
    ["mixed emphasis", fill("*a_ ")],
    ["inner emphasis", fill("a**b")],
    ["strikethrough", fill("~~a")],
    ["brackets", fill("[a]")],
    ["open brackets", fill("&[>")],
    ["open links", fill("[a](")],
    ["open comments", fill("=<!--")],
    ["heading underlines", fill("a\n-\n")],
    ["code marks", fill("`a``b")],
    ["wide table", `${"|a".repeat(1000)}\n${"|-".repeat(1000)}\n${fill("a\n")}`],
    ["empty lines", fill("\n\n)")],
    [
      "ordinary text",
      fill("The **export** of `shop` reads [it](http://a/b).\n\n- a\n- b\n\n|a|b|\n|-|-|\n|1|2|\n\n"),
    ],
  ])("%s do not freeze the page", (_, hostile) => {
    const start = performance.now();
    parseMarkdown(hostile);
    // Far above what a parse takes, so a busy machine passes, and far below the minutes without a limit.
    expect(performance.now() - start).toBeLessThan(5000);
  });

  test("ordinary long text is parsed", () => {
    expect(
      parseMarkdown(
        fill(
          "The **export** of `shop` reads [it](http://a/b).\n\n- The id is a counter, so all orders can be listed one by one\n- b\n\n",
        ),
      ),
    ).not.toBeNull();
    expect(parseMarkdown("- one `a` and **b**\n".repeat(400))).not.toBeNull();
  });
});

test("a line loses its marks for a title", () => {
  expect(plainLine("**Checking the `login` form**")).toBe("Checking the login form");
  expect(plainLine("## Tried [this](http://a) and ![](http://b)")).toBe("Tried this and http://b");
  expect(plainLine("- item")).toBe("item");
  expect(plainLine("2. item")).toBe("2. item");
  expect(plainLine("snake_case_name <b>x</b>")).toBe("snake_case_name <b>x</b>");
  expect(plainLine("Plain")).toBe("Plain");
  expect(plainLine("---")).toBe("---");
  expect(plainLine("```python")).toBe("```python");
  expect(plainLine("")).toBe("");
  expect(plainLine(">".repeat(100_000)).length).toBeLessThan(600);
});
