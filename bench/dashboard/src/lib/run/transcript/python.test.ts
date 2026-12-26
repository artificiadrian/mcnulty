import { expect, test } from "vitest";
import { colorPython } from "./python";

const join = (code: string) =>
  colorPython(code)
    .map((piece) => piece.text)
    .join("");

test("colors the parts of a line", () => {
  const colors = new Map(
    colorPython("for x in get(1): print('a')  # b").map(({ text, color }) => [text, color]),
  );
  expect(colors.get("for")).toBe("text-code-keyword");
  expect(colors.get("get")).toBe("text-code-call");
  expect(colors.get("1")).toBe("text-code-value");
  expect(colors.get("'a'")).toBe("text-code-string");
  expect(colors.get("# b")).toBe("text-dim italic");
});

test("keeps every character, also of broken code and of text that is not Python", () => {
  for (const code of [
    "",
    "\n\n  x = 1\n",
    "def f(:\n\t'open",
    "<script>alert(1)</script>\r\n",
    "curl -s 'http://a' | jq .",
    "not ".repeat(25_000),
  ])
    expect(join(code)).toBe(code);
});
