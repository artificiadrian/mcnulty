import type { Sizes } from "#lib/api/schema.ts";
import { bytes } from "#lib/ui/format.ts";

/** The sizes of a group's bodies, such as "812 B" or "1.2 KB–3.4 KB". Empty when no body had any bytes. */
export function sizeRange({ smallest, largest }: Sizes) {
  if (!largest) return "";
  const ends = [bytes(smallest), bytes(largest)];
  return ends[0] === ends[1] ? bytes(largest) : ends.join("–");
}
