import { expect, test, vi } from "vitest";
import fixture from "./api.fixture.json";
import { askBatches, askRun, askRequest, paths } from "./client";

vi.mock("$app/paths", () => ({ resolve: (path: string) => "/" + path }));

function send(value: unknown, status = 200): typeof fetch {
  return () => Promise.resolve(new Response(JSON.stringify(value), { status }));
}

test("a list refresh cannot hide a stale run or advance its validation time", async () => {
  const path = paths.run({ batch: "b", task: "x/y", attempt: 1 });
  const now = vi.spyOn(Date, "now").mockReturnValue(100);
  try {
    const run = await askRun(send(fixture.runDetail), path);
    now.mockReturnValue(200);
    expect(await askRun(send(null, 503), path)).toBe(run);
    await askBatches(send(fixture.batchList), paths.batches);
    expect(askRun.stale(path)).toEqual({ answered: 100, message: "Bench server not reachable" });
    expect(askBatches.stale(paths.batches)).toBeNull();
    expect(await askRun(send({}), path)).toBe(run);
    expect(askRun.stale(path)).toEqual({ answered: 100, message: "Can't read the server's data" });
    expect(await askRun(send(fixture.runDetail), path)).toBe(run);
    expect(askRun.stale(path)).toBeNull();
    await askRun(send(null, 503), path);
    expect(askRun.stale(path)?.answered).toBe(200);
  } finally {
    now.mockRestore();
  }
});

test("missing resources discard old answers and recover independently", async () => {
  await askRun(send(fixture.runDetail), "removed");
  await expect(askRun(send(null, 404), "removed")).rejects.toMatchObject({ status: 404 });
  await expect(askRun(send(null, 503), "removed")).rejects.toMatchObject({ status: 503 });
  await expect(askRun(send({}), "invalid")).rejects.toMatchObject({ status: 500 });
  await expect(askRun(send(fixture.runDetail), "removed")).resolves.toMatchObject({ attempt: 1 });
});

test("variant IDs and comparison names survive URL encoding", () => {
  expect(paths.batch("b", "before & after")).toBe("/api/batches/b?against=before+%26+after");
  expect(paths.batch("b", null)).toBe("/api/batches/b");
  const turn = paths.turn({ batch: "b", task: "x/y/a b", attempt: 2 }, 3);
  expect(turn).toBe("/api/batches/b/runs/x/y/a%20b/2/turns/3");
  expect(paths.detail(turn, "new")).toBe(turn + "?revision=new");
  expect(paths.detail(turn, "new", "/groups/7")).toBe(turn + "/groups/7?revision=new");
  expect(paths.part(turn, "new", "/requests", { first: 200 }, true)).toBe(
    turn + "/requests?revision=new&first=200&limit=100&errors=true",
  );
  expect(paths.part(turn, "new", "/callbacks", { at: 7 })).toBe(
    turn + "/callbacks?revision=new&at=7&limit=100",
  );
  expect(paths.search("/run", "a&b=ü")).toBe("/run/search?text=a%26b%3D%C3%BC");
});

test("a live run asks only for changes and joins them with what it has", async () => {
  const asked: string[] = [];
  const answer = (value: unknown) => (url: RequestInfo | URL) => {
    asked.push(url as string);
    return Promise.resolve(new Response(JSON.stringify(value)));
  };
  const whole = { ...fixture.runDetail, version: "s-1" };
  const [first, second] = whole.timeline;
  const [slice] = whole.traffic;
  const changed = { ...second, revision: "0-99" };
  const later = { requests: 7, failed: 0, callbacks: 0, time: "2027-01-01T00:00:00Z" };
  const news = {
    ...whole,
    version: "s-2",
    whole: false,
    timeline: [changed],
    traffic: [{ ...slice, requests: 9 }, later],
  };
  const before = await askRun(answer(whole), "live");
  const after = await askRun(answer(news), "live");
  expect(after.timeline.map((turn) => turn.revision)).toEqual([first?.revision, "0-99"]);
  expect(after.timeline[0]).toBe(before.timeline[0]);
  expect(after.traffic).toHaveLength(whole.traffic.length + 1);
  expect([after.traffic[0]?.requests, after.traffic.at(-1)?.requests]).toEqual([9, 7]);

  const nothing = { ...news, timeline: [], traffic: [] };
  const same = await askRun(answer(nothing), "live");
  expect(same.timeline).toEqual(after.timeline);
  expect(await askRun(answer(nothing), "live")).toBe(same);
  // The run has ended, or the server started again.
  const ended = await askRun(answer(fixture.runDetail), "live");
  expect(ended.timeline.map((turn) => turn.revision)).toEqual(whole.timeline.map((turn) => turn.revision));
  await askRun(answer(fixture.runDetail), "live");
  expect(asked).toEqual([
    "live",
    "live?since=s-1",
    "live?since=s-2",
    "live?since=s-2",
    "live?since=s-2",
    "live",
  ]);
});

test("bodies belong to one revision and conflicts cannot reuse old data", async () => {
  const turn = paths.turn({ batch: "b", task: "s/t", attempt: 1 }, 1);
  const old = paths.detail(turn, "old", "/requests/0");
  expect(old).toBe(turn + "/requests/0?revision=old");
  await askRequest(send(fixture.requestBodies), old);
  await expect(askRequest(send(null, 503), paths.detail(turn, "new", "/requests/0"))).rejects.toMatchObject({
    status: 503,
  });
  await expect(askRequest(send(null, 409), old)).rejects.toMatchObject({ status: 409 });
});
