export function splitTask(task: string) {
  const slash = task.indexOf("/");
  return slash < 0 ? { suite: "", name: task } : { suite: task.slice(0, slash), name: task.slice(slash + 1) };
}
