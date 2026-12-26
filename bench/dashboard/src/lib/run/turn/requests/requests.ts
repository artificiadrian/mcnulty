import type { Request, RequestBars } from "#lib/api/schema.ts";
import { loudness } from "#lib/ui/chart.ts";
import { bytes } from "#lib/ui/format.ts";

export const requestColors = { calm: "text-dim", refused: "text-ink", failed: "text-trouble" };

export function requestKind(status: number) {
  if (status >= 500) return "failed";
  return status >= 400 ? "refused" : "calm";
}

/** Tells whether an index still means the same request after a late one shifted the others. */
export function identify({ time, status, ms }: Pick<Request, "time" | "status" | "ms">) {
  return [time, status, ms].join();
}

export function splitUrl(url: string) {
  const at = url.indexOf("?");
  return at < 0 ? { path: url, query: "" } : { path: url.slice(0, at), query: url.slice(at) };
}

/** Which bodies of a request can be read. */
export function previewLabel(
  request: Pick<Request, "sent_preview" | "received_preview" | "received_bytes"> & {
    sent: { bytes: number } | null;
  },
) {
  if (request.sent_preview) return request.received_preview ? "Both" : "Request";
  if (request.received_preview) return "Response";
  return request.received_bytes || request.sent?.bytes ? "No preview" : "";
}

/** JSON bodies read better indented. A cut one no longer parses and stays as it came. */
export function layOut(text: string, type: string | null) {
  if (!type?.includes("json")) return text;
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

const encoder = new TextEncoder();

/** How much of a body of `size` bytes was kept, such as "64.0 KB of 1.2 MB", or undefined when all of it was. */
export function cutBody(text: string, size: number) {
  const kept = encoder.encode(text).length;
  return kept < size ? `${bytes(kept)} of ${bytes(size)}` : undefined;
}

/** The slowest of the bars in milliseconds, at least 1 so that it can divide. */
export function slowestOf(bars: RequestBars["bars"]) {
  return bars.reduce((max, bar) => Math.max(max, bar.ms ?? 0), 1);
}

/** One SVG path per kind of request. Bars stand `pitch` apart, and the slowest is `height` tall. */
export function drawBars(bars: RequestBars["bars"], pitch: number, height: number) {
  const slowest = slowestOf(bars);
  const paths = { calm: "", refused: "", failed: "" };
  bars.forEach(({ ms, status }, index) => {
    const tall = Math.max(2, loudness(ms ?? 0, slowest) * height);
    const wide = (pitch > 3 ? pitch - 1.5 : pitch * 0.75).toFixed(2);
    paths[requestKind(status)] +=
      `M${(index * pitch).toFixed(2)} ${(height - tall).toFixed(1)}h${wide}V${height}h-${wide}z`;
  });
  return paths;
}
