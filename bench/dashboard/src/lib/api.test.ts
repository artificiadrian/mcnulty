import { expect, test, vi } from "vitest";
import fixture from "./api.fixture.json";
import { askBatches, askRun, paths } from "./api";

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
