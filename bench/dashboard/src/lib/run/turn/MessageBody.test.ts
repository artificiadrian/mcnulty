import { render } from "svelte/server";
import { expect, test } from "vitest";
import type { Omission } from "#lib/api/schema.ts";
import MessageBody from "./MessageBody.svelte";

function show(omitted: Omission, onsample?: () => void) {
  const props = { title: "Response" as const, size: 5, text: "", omitted, onsample };
  return render(MessageBody, { props }).body;
}

test("a missing body says why, and only a similar one offers its sample", () => {
  const open = () => {};
  expect(show("alike", open)).toContain("Like the ones shown above, not saved");
  expect(show("alike", open)).toContain("Open sample");
  expect(show("alike")).not.toContain("Open sample");
  expect(show("turn_limit", open)).toContain("Turn's body limit reached");
  expect(show("turn_limit", open)).not.toContain("Open sample");
  expect(show("limit")).toContain("Not saved, run's body limit reached");
});
