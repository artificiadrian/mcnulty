import { runs } from "#lib/outcome/made-up.ts";
import { groupTasks } from "./tasks";

export const tasks = groupTasks({
  runs,
  tasks: {
    "s/solved": { rate: 1, before: 0.5, change: 0.5 },
    "s/mixed": { rate: 0.5, before: 1, change: -0.5 },
    "s/failed": { rate: 0, before: 0, change: 0 },
    "s/error": { rate: null, before: null, change: null },
    "s/waiting": { rate: null, before: null, change: null },
  },
});
export const start = { filter: "all", query: "", sort: "result", direction: "down" } as const;

export function find(name: string) {
  const task = tasks.find((task) => task.name === name);
  if (!task) throw new Error(name);
  return task;
}
