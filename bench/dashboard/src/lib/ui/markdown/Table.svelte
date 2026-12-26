<script lang="ts">
  import Inlines from "./Inlines.svelte";
  import type { Cell } from "./parse";

  let { head, rows }: { head: Cell[]; rows: Cell[][] } = $props();

  const sides = { left: "text-left", right: "text-right", center: "text-center" };

  function side({ align }: Cell) {
    return sides[align ?? "left"];
  }
</script>

<div class="overflow-x-auto">
  <table class="text-xs/5">
    <thead class="text-dim">
      <tr>
        {#each head as cell, index (index)}
          <th class={["px-3 py-1 font-medium first:pl-0", side(cell)]}>
            <Inlines nodes={cell.children} />
          </th>
        {/each}
      </tr>
    </thead>
    <tbody>
      {#each rows as cells, index (index)}
        <tr class="border-t border-line">
          {#each cells as cell, index (index)}
            <td class={["px-3 py-1 align-top first:pl-0", side(cell)]}>
              <Inlines nodes={cell.children} />
            </td>
          {/each}
        </tr>
      {/each}
    </tbody>
  </table>
</div>
