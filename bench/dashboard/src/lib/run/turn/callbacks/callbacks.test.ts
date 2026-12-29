import { render } from "svelte/server";
import { expect, test } from "vitest";
import type { Callback } from "#lib/api/schema.ts";
import Callbacks from "./Callbacks.svelte";
import { countShown } from "./callbacks";

test("the count names the whole only when the list lacks some", () => {
  expect(countShown(3, 3)).toBe("3");
  expect(countShown(100, 1240)).toBe("First 100 of 1,240");
  // A live turn's list can load after its count.
  expect(countShown(4, 3)).toBe("4");
});

test("a callback's method, URL and sender are shown as text", () => {
  const callback: Callback = {
    id: 1,
    time: 1000,
    sender: "<i>172.18.0.2</i>",
    method: "<b>GET</b>",
    host: "agent",
    url: "/<img src=x onerror=alert(1)>?q=<script>",
    body: "",
    omitted: null,
    bytes: 0,
    sample: null,
  };
  const { body } = render(Callbacks, { props: { callbacks: [callback], total: 1, start: 0 } });
  expect(body).not.toMatch(/<(i|b|img|script)[ >]/);
  expect(body).toContain("&lt;img src=x");
});
