<script lang="ts">
  import Search from "@lucide/svelte/icons/search";

  /** `small` fits a row of filters. */
  let {
    label,
    placeholder,
    value = $bindable(),
    small = false,
  }: { label: string; placeholder: string; value: string; small?: boolean } = $props();
</script>

<label class={["relative block", small && "min-w-24"]}>
  <Search class={["pointer-events-none absolute top-2 left-2 text-dim", small ? "size-3" : "size-4"]} />
  <input
    type="search"
    aria-label={label}
    {placeholder}
    bind:value
    class={[
      "rounded-md border border-line bg-raised text-xs text-ink placeholder:text-dim hover:border-edge",
      small ? "h-7 w-48 max-w-full px-3 pl-7" : "h-8 w-72 pr-3 pl-8",
    ]}
  />
</label>
