import type { Turn } from "#lib/api/schema.ts";

/** A turn that shortened the context, with the input tokens around it. */
export interface Compacted {
  turn: number;
  before: number;
  /** Null until a later turn has a reply. */
  after: number | null;
  /** How many calls the model asked to keep. McNulty keeps more than these. */
  kept: number;
}

export function compactions(turns: Turn[]): Compacted[] {
  return turns.flatMap((turn, index) => {
    if (!turn.compaction) return [];
    // A failed model call has no token count, so it says nothing about the new context.
    const next = turns.slice(index + 1).find((later) => later.replied !== null && !later.failure);
    return [
      {
        turn: turn.number,
        before: turn.input_tokens,
        after: next?.input_tokens ?? null,
        kept: turn.compaction.kept,
      },
    ];
  });
}
