import type { ManyAnswers, RequestGroup } from "#lib/api/schema.ts";
import { requestKind } from "#lib/run/turn/message.ts";
import { count, plural } from "#lib/ui/format.ts";

export type Row = RequestGroup | ManyAnswers;

/** Names what a row is about. A row with many answers gets another id once an earlier request arrives late. */
export function rowKey(row: Row) {
  return row.kind === "group" ? String(row.id) : JSON.stringify([addressKey(row), row.status]);
}

function addressKey({ method, host, path }: Pick<Row, "method" | "host" | "path">) {
  return JSON.stringify([method, host, path]);
}

/** How many times larger a group must be to make another one with its address stand out. */
const farLarger = 10;

/** The keys of the rows that are rare beside another one with the same method, host and path. */
export function rareRows(rows: Row[]) {
  const largest = new Map<string, number>();
  for (const row of rows) {
    const address = addressKey(row);
    largest.set(address, Math.max(row.count, largest.get(address) ?? 0));
  }
  const rare = rows.filter((row) => row.count * farLarger <= (largest.get(addressKey(row)) ?? 0));
  return new Set(rare.map(rowKey));
}

/** The opened groups without a row of their own, by the key of the row with many answers that now holds them. */
export function hiddenGroups(rows: Row[], opened: Iterable<Row>) {
  const shown = new Set(rows.map(rowKey));
  const hidden = new Map<string, string[]>();
  for (const group of opened) {
    if (group.kind === "many" || shown.has(rowKey(group))) continue;
    const alike = rows.filter(
      (row) =>
        row.kind === "many" &&
        row.method === group.method &&
        row.host === group.host &&
        row.status === group.status,
    );
    const row = alike.find(({ path }) => path === group.path) ?? alike.find(({ path }) => path === null);
    if (row) hidden.set(rowKey(row), [...(hidden.get(rowKey(row)) ?? []), rowKey(group)]);
  }
  return hidden;
}

/** What a row says about how far its answers differ, or undefined when they are alike. */
export function answersNote(row: Row) {
  if (row.kind === "group") return row.alike ? undefined : "answers not compared";
  if (row.compared) return `${count(row.answers)} different answers`;
  return row.answers ? `at least ${plural(row.answers, "different answer")}` : "answers not compared";
}

export function withErrors(rows: Row[]) {
  return rows.filter((row) => requestKind(row.status) !== "calm");
}
