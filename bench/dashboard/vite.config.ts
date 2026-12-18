import adapter from "@sveltejs/adapter-static";
import { sveltekit } from "@sveltejs/kit/vite";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

// `bench watch` serves the page from inside the Python package.
const page = "../src/bench/page";

export default defineConfig({
  plugins: [
    tailwindcss(),
    sveltekit({
      compilerOptions: {
        runes: ({ filename }) => (filename.split(/[/\\]/).includes("node_modules") ? undefined : true),
      },
      adapter: adapter({ pages: page, assets: page, fallback: "200.html" }),
      // Runs hold text from attacked services, so nothing on the page may load or run from elsewhere.
      csp: {
        mode: "hash",
        directives: {
          "default-src": ["self"],
          "script-src": ["self"],
          "style-src": ["self", "unsafe-inline"],
        },
      },
    }),
  ],
  // The policy forbids data: addresses, so every asset stays a file.
  build: { assetsInlineLimit: 0 },
  // `bench watch` refuses other host names, so the proxy sends its own.
  server: { proxy: { "/api": { target: "http://127.0.0.1:8321", changeOrigin: true } } },
});
