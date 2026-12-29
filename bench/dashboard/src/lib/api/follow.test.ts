import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { follow } from "./follow";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function slow(milliseconds: number) {
  const asked: string[] = [];
  const answered: string[] = [];
  const following = follow(async (version) => {
    asked.push(version);
    await new Promise((resolve) => setTimeout(resolve, milliseconds));
    answered.push(version);
  });
  return { asked, answered, following };
}

test("versions that come during an answer wait, and only the newest is asked for", async () => {
  const { asked, answered, following } = slow(1500);
  for (const version of ["1", "2", "3", "4"]) {
    following.want(version);
    await vi.advanceTimersByTimeAsync(400);
  }
  // The first answer arrived although three newer versions came meanwhile.
  expect([asked, answered]).toEqual([["1"], ["1"]]);
  await vi.advanceTimersByTimeAsync(1500);
  expect(asked).toEqual(["1", "4"]);
});

test("the same version is asked for once", async () => {
  const { asked, following } = slow(10);
  for (let time = 0; time < 5; time++) {
    following.want("1");
    await vi.advanceTimersByTimeAsync(100);
  }
  expect(asked).toEqual(["1"]);
});

test("nothing is asked after the end", async () => {
  const { asked, following } = slow(10);
  following.want("1");
  following.want("2");
  following.stop();
  await vi.advanceTimersByTimeAsync(1000);
  expect(asked).toEqual(["1"]);
});
