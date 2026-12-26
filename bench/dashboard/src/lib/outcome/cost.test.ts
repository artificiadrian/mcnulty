import { expect, test } from "vitest";
import { charge, runCost, totalCost } from "./cost";

test("known charges and partial spending add up before flooring a subtotal", () => {
  const known = Array.from({ length: 10 }, () => ({ usd: 0.1, lost_usd: 0, spent: 0 }));
  expect(totalCost(known)).toBe("$1.00");
  expect(totalCost([...known, { usd: null, lost_usd: 0, spent: 0 }])).toBe("≥$1.00");
  expect(totalCost([...known, { usd: null, lost_usd: 0, spent: 0.009999999 }])).toBe("≥$1.00");
});

test("lost replies turn a cost into an upper bound", () => {
  expect(runCost({ usd: 0.0312, lost_usd: 0.03, spent: 0 })).toBe("≤$0.032");
  expect(runCost({ usd: 0.03, lost_usd: 0.03, spent: 0 })).toBe("≤$0.030");
  expect(runCost({ usd: null, lost_usd: 0.03, spent: 0.05 })).toBe("≥$0.020");
  const lost = { usd: 1.001, lost_usd: 0.03, spent: 0 };
  expect(totalCost([lost])).toBe("≤$1.01");
  expect(totalCost([lost, { usd: null, lost_usd: 0, spent: 0 }])).toBe("≥$0.971");
  expect(charge({ usd: 0.5, lost_usd: 0.1, unknown: 0 })).toBe("≤$0.500");
  expect(charge({ usd: 0.5, lost_usd: 0.1, unknown: 1 })).toBe("≥$0.400");
});
