import type { Stretch, StripPart } from "#lib/api/schema.ts";
import { loopLength } from "#lib/outcome/repeats.ts";
import { loudness } from "#lib/ui/chart.ts";

/** The most parts the server sends. */
export const stripColumns = 40;
const stripFull = 20;

/** SVG paths of a run's strip, one bar per part, two units apart and `height` units high. */
export function stripPaths(parts: StripPart[], height: number, stretch: Stretch | null) {
  const paths = { calm: "", repeated: "", failed: "" };
  const loop = loopLength(stretch) ? stretch : null;
  parts.forEach(({ first, last, requests, failed }, index) => {
    const bar = Math.max(1, Math.round(loudness(requests, stripFull) * height));
    const bad = failed ? Math.min(bar, Math.max(2, Math.round((bar * failed) / requests))) : 0;
    const repeated = loop && loop.first <= first && last <= loop.last;
    if (bar > bad)
      paths[repeated ? "repeated" : "calm"] += `M${index * 2} ${height - bar}h1v${bar - bad}h-1z`;
    if (bad) paths.failed += `M${index * 2} ${height - bad}h1v${bad}h-1z`;
  });
  return paths;
}

/** The index of the part that holds a turn, or null. */
export function stripIndex(parts: StripPart[], turn: number | null) {
  const index = turn === null ? -1 : parts.findIndex((part) => part.first <= turn && turn <= part.last);
  return index < 0 ? null : index;
}
