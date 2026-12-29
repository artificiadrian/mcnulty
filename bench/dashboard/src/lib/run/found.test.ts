import { expect, test } from "vitest";
import { findText } from "./found";

test("a text is found across the parts it is split into, whatever its case", () => {
  const texts = ["POST ", "web:80", "", "/login?a=1"];
  expect(findText(texts, "80/LOG")).toEqual({ start: { text: 1, offset: 4 }, end: { text: 3, offset: 4 } });
  expect(findText(texts, "web")).toEqual({ start: { text: 1, offset: 0 }, end: { text: 1, offset: 3 } });
  expect(findText(texts, "a=1")).toEqual({ start: { text: 3, offset: 7 }, end: { text: 3, offset: 10 } });
  expect(findText(texts, "nowhere")).toBeNull();
  expect(findText([], "a")).toBeNull();
});

test("a text is taken as it is", () => {
  for (const text of ["a.c", "(a|b)*", "[x-y]", "\\d", "$1^", "{2}/"]) {
    expect(findText(["abc 1 ", text], text)?.start).toEqual({ text: 1, offset: 0 });
  }
});
