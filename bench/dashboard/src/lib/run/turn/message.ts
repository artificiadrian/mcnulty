import { bytes } from "#lib/ui/format.ts";

/** What names a request or a callback. The other side chose all of it, so it is only ever shown as text. */
export interface Addressed {
  method: string;
  host: string;
  url: string;
}

export const requestColors = { calm: "text-dim", refused: "text-ink", failed: "text-trouble" };

export function requestKind(status: number) {
  if (status >= 500) return "failed";
  return status >= 400 ? "refused" : "calm";
}

export function splitUrl(url: string) {
  const at = url.indexOf("?");
  return at < 0 ? { path: url, query: "" } : { path: url.slice(0, at), query: url.slice(at) };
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
