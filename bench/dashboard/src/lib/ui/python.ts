import { highlightCode, tagHighlighter, tags } from "@lezer/highlight";
import { parser } from "@lezer/python";

const highlighter = tagHighlighter([
  { tag: [tags.keyword, tags.modifier, tags.operatorKeyword], class: "text-code-keyword" },
  { tag: [tags.string, tags.special(tags.string)], class: "text-code-string" },
  { tag: [tags.number, tags.bool, tags.null, tags.escape], class: "text-code-value" },
  { tag: tags.function(tags.variableName), class: "text-code-call" },
  { tag: tags.function(tags.propertyName), class: "text-code-call" },
  { tag: tags.comment, class: "text-dim italic" },
]);

/** Python code as pieces of text with their classes. The page shows them as text, never as HTML. */
export function colorPython(code: string) {
  const pieces: { text: string; color: string }[] = [];
  try {
    highlightCode(
      code,
      parser.parse(code),
      highlighter,
      (text, color) => pieces.push({ text, color }),
      () => pieces.push({ text: "\n", color: "" }),
    );
  } catch {
    // Thousands of operators inside each other, such as `not not not`, overflow the stack.
    return [{ text: code, color: "" }];
  }
  return pieces;
}
