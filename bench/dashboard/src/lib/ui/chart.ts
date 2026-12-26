/** A bar's height from 0 to 1. Square roots keep one request visible beside a scan of hundreds. */
export function loudness(value: number, full: number) {
  return value <= 0 ? 0 : Math.min(1, Math.sqrt(value / full));
}
