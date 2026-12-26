export const requestColors = { calm: "text-dim", refused: "text-ink", failed: "text-trouble" };

export function requestKind(status: number) {
  if (status >= 500) return "failed";
  return status >= 400 ? "refused" : "calm";
}
