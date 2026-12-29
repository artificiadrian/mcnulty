import { render } from "svelte/server";
import { expect, test } from "vitest";
import type { CallbackGroup } from "#lib/api/schema.ts";
import CallbackGroups from "./CallbackGroups.svelte";

const group: CallbackGroup = {
  id: 1,
  sender: "<i>172.18.0.2</i>",
  method: "<b>GET</b>",
  host: "agent",
  path: "/#",
  url: "/<img src=x onerror=alert(1)>?q=<script>",
  body: "<u>1</u>",
  omitted: null,
  count: 1,
  first: 1000,
  bytes: { smallest: 8, largest: 8 },
};

function show(groups: CallbackGroup[]) {
  const loading = { loading: false, failed: false, onretry: () => undefined };
  return render(CallbackGroups, { props: { groups, start: 0, address: "", revision: "", ...loading } }).body;
}

test("what the target sent is shown as text", () => {
  const body = show([group]);
  expect(body).not.toMatch(/<(i|b|u|img|script)[ >]/);
  expect(body).toContain("&lt;img src=x");
});

test("a group names its pattern, and a single callback its whole path", () => {
  const many = show([{ ...group, count: 1240, url: null }]);
  expect(many).toContain("1,240");
  expect(many).toContain("/#");
  expect(show([{ ...group, url: "/hook/7" }])).toContain("/hook/7");
});
