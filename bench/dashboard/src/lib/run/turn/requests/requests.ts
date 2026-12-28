import type { Request, RequestBars } from "#lib/api/schema.ts";
import { requestKind } from "#lib/run/turn/message.ts";
import { loudness } from "#lib/ui/chart.ts";

/** Tells whether an index still means the same request after a late one shifted the others. */
export function identify({ time, status, ms }: Pick<Request, "time" | "status" | "ms">) {
  return [time, status, ms].join();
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
