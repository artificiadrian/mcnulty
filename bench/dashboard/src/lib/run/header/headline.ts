import type { Run } from "#lib/api/schema.ts";
import { endings } from "#lib/outcome/status.ts";

/** What ended the run, unless its status already says enough. */
export function headline({ status, ending }: Pick<Run, "status" | "ending">) {
  if (!ending || status === "pass") return null;
  if (status === "error" && (ending === "reply" || ending === "stopped")) return null;
  return endings[ending];
}
