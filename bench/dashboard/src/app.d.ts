import type { BatchDetail, BatchSummary, RunDetail } from "#lib/api/schema.ts";

declare global {
  namespace App {
    interface PageData {
      address?: string;
      batches: BatchSummary[];
      batch?: BatchDetail;
      run?: RunDetail;
    }
  }
}
