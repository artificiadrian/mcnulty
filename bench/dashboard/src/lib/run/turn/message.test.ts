import { expect, test } from "vitest";
import { cutBody, layOut, splitUrl } from "./message";

test("splitUrl parts the path from everything after the first question mark", () => {
  expect(splitUrl("/a/b")).toEqual({ path: "/a/b", query: "" });
  expect(splitUrl("/a?next=/b?c")).toEqual({ path: "/a", query: "?next=/b?c" });
});

test("layOut indents whole JSON and leaves the rest alone", () => {
  expect(layOut('{"a":1}', "application/json")).toBe('{\n  "a": 1\n}');
  expect(layOut('{"a":', "application/json")).toBe('{"a":');
  expect(layOut('{"a":1}', "text/plain")).toBe('{"a":1}');
  expect(layOut('{"a":1}', null)).toBe('{"a":1}');
});

test("cutBody counts bytes, not characters", () => {
  expect(cutBody("é", 2)).toBeUndefined();
  expect(cutBody("é", 2000)).toBe("2 B of 2.0 KB");
});
