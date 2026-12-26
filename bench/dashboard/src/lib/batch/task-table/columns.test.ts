import { expect, test } from "vitest";
import { besideMark } from "./columns";

test("drops the ending and then the strip as attempts grow", () => {
  expect(besideMark(3)).toEqual({ strip: true, ending: true });
  expect(besideMark(4)).toEqual({ strip: true, ending: false });
  expect(besideMark(5)).toEqual({ strip: false, ending: false });
});
