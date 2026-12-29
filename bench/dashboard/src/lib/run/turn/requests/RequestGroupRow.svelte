<script lang="ts">
  import type { Snippet } from "svelte";
  import GroupRow from "#lib/run/turn/GroupRow.svelte";
  import { requestColors, requestKind } from "#lib/run/turn/message.ts";
  import MessageAddress from "#lib/run/turn/MessageAddress.svelte";
  import { milliseconds } from "#lib/ui/format.ts";
  import { answersNote, type Row } from "./groups";

  /** Similar requests on one row, or requests whose answers all differ. */
  let {
    row,
    rare = false,
    host,
    start,
    open,
    onclick,
    children,
  }: {
    row: Row;
    /** Whether it is the odd one beside a far larger group. */
    rare?: boolean;
    /** Whether to name the host, for a turn that asked several. */
    host: boolean;
    /** When the turn started. */
    start: number;
    open: boolean;
    onclick: () => void;
    children: Snippet;
  } = $props();

  const kind = $derived(requestKind(row.status));
  const note = $derived(answersNote(row));
  const url = $derived(row.kind === "group" ? (row.url ?? row.path) : row.path);
</script>

<GroupRow
  times={row.count}
  {rare}
  sizes={row.received}
  sizeOf="Response body"
  first={row.first - start}
  {open}
  {onclick}
  {children}
>
  {#snippet what()}
    {#if row.method === null}
      <span class="truncate text-dim">Unmatched response</span>
    {:else}
      <MessageAddress sent={{ method: row.method, host: row.host ?? "", url }} {host} followed />
    {/if}
    <span class={["shrink-0 font-medium", kind === "failed" ? requestColors.failed : "text-ink"]}>
      {row.status}
    </span>
    {#if note}<span class="shrink-0 text-text">{note}</span>{/if}
  {/snippet}
  {#snippet facts()}
    <span class="w-14 shrink-0 text-right text-dim" title="Usual response time">
      {row.ms === null ? "" : milliseconds(row.ms)}
    </span>
  {/snippet}
</GroupRow>
