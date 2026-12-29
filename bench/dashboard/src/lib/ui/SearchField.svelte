<script lang="ts">
  import Search from "@lucide/svelte/icons/search";

  /** `small` fits a row of filters, and `wide` fills a column. */
  let {
    label,
    placeholder,
    value = $bindable(),
    small = false,
    wide = false,
  }: { label: string; placeholder: string; value: string; small?: boolean; wide?: boolean } = $props();

  const compact = $derived(small || wide);
</script>

<label class={["relative block", small && "min-w-24", wide && "w-full"]}>
  <Search class={["pointer-events-none absolute top-2 left-2 text-dim", compact ? "size-3" : "size-4"]} />
  <input
    type="search"
    maxlength={1000}
    aria-label={label}
    {placeholder}
    bind:value
    class={[
      "rounded-md border border-line bg-raised text-xs text-ink placeholder:text-dim hover:border-edge",
      compact ? "h-7 px-3 pl-7" : "h-8 w-72 pr-3 pl-8",
      small && "w-48 max-w-full",
      wide && "w-full",
    ]}
  />
</label>
