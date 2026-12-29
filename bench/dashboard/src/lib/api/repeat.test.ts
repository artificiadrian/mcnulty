import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { repeat, type Tab } from "./repeat";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

function tab(hidden: boolean) {
  const events = new EventTarget();
  return {
    hidden,
    addEventListener: events.addEventListener.bind(events) as Tab["addEventListener"],
    removeEventListener: events.removeEventListener.bind(events) as Tab["removeEventListener"],
    show(shown: boolean) {
      this.hidden = !shown;
      events.dispatchEvent(new Event("visibilitychange"));
    },
  };
}

const answered = () => Promise.resolve();

test("a visible tab asks after each pause", async () => {
  const ask = vi.fn(answered);
  const stop = repeat(ask, () => 1000, tab(false));
  expect(ask).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(3000);
  expect(ask).toHaveBeenCalledTimes(3);
  stop();
  await vi.advanceTimersByTimeAsync(3000);
  expect(ask).toHaveBeenCalledTimes(3);
});

test("a hidden tab asks nothing and asks at once when it is shown", async () => {
  const ask = vi.fn(answered);
  const page = tab(false);
  const stop = repeat(ask, () => 1000, page);
  await vi.advanceTimersByTimeAsync(1000);
  page.show(false);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(ask).toHaveBeenCalledTimes(1);
  page.show(true);
  expect(ask).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1000);
  expect(ask).toHaveBeenCalledTimes(3);
  stop();
  page.show(true);
  expect(ask).toHaveBeenCalledTimes(3);
});

test("a tab opened in the background waits until it is shown", async () => {
  const ask = vi.fn(answered);
  const page = tab(true);
  repeat(ask, () => 1000, page);
  await vi.advanceTimersByTimeAsync(5000);
  expect(ask).not.toHaveBeenCalled();
  page.show(true);
  expect(ask).toHaveBeenCalledTimes(1);
});

test("a tab that comes back before its answer does not ask twice", async () => {
  let answer = () => {};
  const ask = vi.fn(() => new Promise<void>((resolve) => (answer = resolve)));
  const page = tab(false);
  repeat(ask, () => 1000, page);
  await vi.advanceTimersByTimeAsync(1000);
  page.show(false);
  page.show(true);
  expect(ask).toHaveBeenCalledTimes(1);
  answer();
  await vi.advanceTimersByTimeAsync(1000);
  expect(ask).toHaveBeenCalledTimes(2);
});
