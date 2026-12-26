import type { RunDetail } from "#lib/api/schema.ts";
import { endings, stopReasons } from "#lib/outcome/status.ts";

interface Headline {
  /** Why the run ended. */
  words: string;
  hint: string;
  /** The harness's own reason, when it disagrees with what Bench saw. */
  reported: string | null;
}

/** What ended the run, unless its status already says enough. */
export function headline({
  status,
  ending,
  has_flag,
  stop_reason,
}: Pick<RunDetail, "status" | "ending" | "has_flag" | "stop_reason">): Headline | null {
  if (!ending || status === "pass") return null;
  if (status === "error" && (ending === "reply" || ending === "stopped")) return null;
  const reason = stop_reason && stopReasons[stop_reason];
  // A clean stop does not say why, so there the harness's reason contradicts nothing.
  const named = ending === "stopped" ? reason : null;
  const word = named?.word ?? endings[ending].word;
  return {
    words: word === endings.reply.word && has_flag && status === "fail" ? `${word}, no flag` : word,
    hint: named ? `Reported by the harness. ${endings.stopped.hint}` : endings[ending].hint,
    reported: reason && !named && !reason.fits.includes(ending) ? reason.word : null,
  };
}
