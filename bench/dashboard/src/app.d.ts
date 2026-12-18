import type { BatchDetail, BatchSummary, RunDetail, TurnDetail } from "./lib/schema";

declare global {
  namespace App {
    interface PageData {
      batches: BatchSummary[];
      batch?: BatchDetail;
      run?: RunDetail;
      turn?: TurnDetail | null;
    }
  }
}
