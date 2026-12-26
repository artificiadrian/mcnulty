import { expect, test } from "vitest";
import { countRequests, serverErrors } from "#lib/run/turns.ts";
import {
  cutBody,
  drawBars,
  identify,
  layOut,
  previewLabel,
  requestKind,
  slowestOf,
  splitUrl,
} from "./requests";

test("status classes separate refused and failed requests", () => {
  expect([200, 404, 499, 302, 500, 503].map(requestKind)).toEqual([
    "calm",
    "refused",
    "refused",
    "calm",
    "failed",
    "failed",
  ]);
  const statuses = { "2xx": 3, "4xx": 2, "5xx": 1 };
  expect([0, 4, 5].map((lowest) => countRequests(statuses, lowest))).toEqual([6, 3, 1]);
  expect(serverErrors({ statuses })).toBe(1);
  expect(countRequests({})).toBe(0);
});

test("a request keeps its identity only with its time, status and duration", () => {
  const request = { time: 1000, status: 200, ms: 12 };
  expect(identify({ ...request })).toBe(identify(request));
  for (const change of [{ time: 1001 }, { status: 404 }, { ms: null }])
    expect(identify({ ...request, ...change })).not.toBe(identify(request));
});

test("splitUrl parts the path from everything after the first question mark", () => {
  expect(splitUrl("/a/b")).toEqual({ path: "/a/b", query: "" });
  expect(splitUrl("/a?next=/b?c")).toEqual({ path: "/a", query: "?next=/b?c" });
});

test("previewLabel names the bodies that were saved", () => {
  const request = { sent: { bytes: 5 }, received_bytes: 5, sent_preview: null, received_preview: null };
  expect(previewLabel({ ...request, sent_preview: "a", received_preview: "b" })).toBe("Both");
  expect(previewLabel({ ...request, sent_preview: "a" })).toBe("Request");
  expect(previewLabel({ ...request, received_preview: "b" })).toBe("Response");
  expect(previewLabel(request)).toBe("No preview");
  expect(previewLabel({ ...request, sent: null, received_bytes: 0 })).toBe("");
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

test("drawBars draws each request in the path of its kind", () => {
  const bars = [
    { ms: 100, status: 200 },
    { ms: null, status: 404 },
    { ms: 100, status: 500 },
  ];
  expect(slowestOf(bars)).toBe(100);
  expect(slowestOf([])).toBe(1);
  expect(drawBars(bars, 10, 28)).toEqual({
    calm: "M0.00 0.0h8.50V28h-8.50z",
    refused: "M10.00 26.0h8.50V28h-8.50z",
    failed: "M20.00 0.0h8.50V28h-8.50z",
  });
  expect(drawBars(bars, 2, 28).calm).toBe("M0.00 0.0h1.50V28h-1.50z");
});
