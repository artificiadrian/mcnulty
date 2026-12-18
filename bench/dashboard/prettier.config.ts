import type { Config } from "prettier";

export default {
  printWidth: 110,
  plugins: ["prettier-plugin-svelte", "prettier-plugin-tailwindcss"],
  tailwindStylesheet: "src/app.css",
  overrides: [{ files: "*.svelte", options: { parser: "svelte" } }],
} satisfies Config & { tailwindStylesheet: string };
