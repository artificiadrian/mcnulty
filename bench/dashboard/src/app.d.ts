import type { BatchDetail, BatchSummary, RunDetail, TurnDetail } from "./lib/api/schema";

declare global {
  namespace App {
    interface PageData {
      address?: string;
      batches: BatchSummary[];
      batch?: BatchDetail;
      run?: RunDetail;
      turn?: TurnDetail | null;
    }
  }
}
