import betterTailwindcss from "eslint-plugin-better-tailwindcss";
import svelte from "eslint-plugin-svelte";
import { type Config, defineConfig, globalIgnores } from "eslint/config";
import tseslint from "typescript-eslint";

const tailwind = {
  plugins: { "better-tailwindcss": betterTailwindcss },
  settings: { "better-tailwindcss": { entryPoint: "src/app.css" } },
  rules: {
    "better-tailwindcss/no-deprecated-classes": "error",
    "better-tailwindcss/enforce-canonical-classes": "error",
    "better-tailwindcss/no-conflicting-classes": "error",
    "better-tailwindcss/no-unknown-classes": "error",
    // The page keeps to Tailwind's scales so every edge lands on the 4px grid. See AGENTS.md.
    "better-tailwindcss/no-restricted-classes": [
      "error",
      {
        restrict: [
          {
            pattern: "-[1-9]\\d*\\.5$",
            message: "Use whole spacing steps; only 0.5 is allowed, for 2px lines.",
          },
          { pattern: "/\\d+\\.5$", message: "Use a line height on the 4px grid." },
          { pattern: "^(?:[\\w-]+:)*(?:text|leading|tracking)-\\[", message: "Use the type scale." },
          { pattern: "^(?:[\\w-]+:)*(?:min|max)-\\[", message: "Use the breakpoints sm to 2xl." },
          {
            pattern: "\\[[^\\]]*\\d(?:px|rem|em|ch)",
            message: "Use --spacing() or a scale step, not a raw length.",
          },
        ],
      },
    ],
  },
} satisfies Config;

export default defineConfig(
  globalIgnores(["node_modules", ".svelte-kit"]),
  tseslint.configs.recommendedTypeChecked,
  svelte.configs.recommended,
  {
    languageOptions: { parserOptions: { projectService: true, extraFileExtensions: [".svelte"] } },
    rules: {
      "@typescript-eslint/switch-exhaustiveness-check": "error",
      "@typescript-eslint/naming-convention": [
        "error",
        {
          selector: "variable",
          modifiers: ["const"],
          format: ["camelCase", "PascalCase"],
          leadingUnderscore: "allow",
        },
      ],
    },
  },
  {
    files: ["**/*.svelte", "**/*.svelte.ts"],
    languageOptions: { parserOptions: { parser: tseslint.parser } },
  },
  { files: ["src/**/*.svelte", "src/**/*.ts"], ...tailwind },
);
