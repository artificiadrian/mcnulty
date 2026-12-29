import type { BatchSummary, Run } from "#lib/api/schema.ts";
import { atMost, money } from "#lib/ui/format.ts";

/** `spent` is unknown while the timeline is still read. */
type Charged = Pick<Run, "usd" | "lost_usd"> & Partial<Pick<Run, "spent">>;

/** What runs cost together: exact, at most when replies were lost, or at least when a charge is unknown. */
export function totalCost(runs: readonly Charged[]) {
  return charge({
    usd: sum(runs.map((run) => run.usd ?? run.spent ?? 0)),
    lost_usd: sum(runs.map((run) => run.lost_usd)),
    unknown: runs.filter((run) => run.usd === null).length,
  });
}

export function runCost(run: Charged) {
  return totalCost([run]);
}

export function charge({ usd, lost_usd, unknown }: Omit<BatchSummary["spending"], "runs">) {
  // Without the lost replies' highest prices, a sum with unknown charges is still a lower bound.
  if (unknown) return money(null, Math.max(0, sum([usd, -lost_usd])));
  return lost_usd ? atMost(usd) : money(usd);
}

/** Add in whole nanodollars, so a rounding error cannot lower a bound by a cent. */
function sum(amounts: number[]) {
  return amounts.reduce((total, usd) => total + Math.round(usd * 1e9), 0) / 1e9;
}
