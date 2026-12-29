# Bench dashboard

A SvelteKit static page that `pnpm build` writes to `../src/bench/page/`. `bench watch` serves it with data from `src/bench/dashboard/`, which reads runs through `src/bench/analysis/`. Test it only with made-up runs, never real ones (see the root `AGENTS.md`).

`bench watch` always shows the real runs in `bench/runs/`. To see the page with made-up runs, build a temporary folder as the `library` fixture in `bench/tests/conftest.py` does, and serve `make_app(folder)` from `bench/src/bench/dashboard/api.py` with `uvicorn`. Run `pnpm build` first, and open it as `localhost`, because the server refuses other host names.

Check every change with `pnpm check`, `pnpm lint`, `pnpm test` and `pnpm build`, then screenshot the changed states.

## Scope

- Support desktop browsers 1024px wide (`lg`) and up. Phones and narrow windows are out of scope, so write no layouts, navigation or breakpoints below `lg`; they only add code.
- Bench is in development. Change URLs, settings, components and the data the page receives outright, and write no compatibility paths for old links or saved views.
- Saved batches must keep opening, because their runs cost money and cannot be repeated. That covers `batch.json`, `summary.json`, `result.json`, `timeline.db` and the model log. A `digest.json` is rebuilt.

## Look

- Keep it a dense, dark tool for judging agents: small type, tight rows, real data. Remove a label or fact before adding one. Avoid hero sections, giant headings and decorative charts, because the owner rejected all three.
- Use only the colour tokens in `src/app.css`, never Tailwind's palette. Greys carry structure, white is the one accent, and the other colours each mean a state: green solved and the flag, red failed, orange errored, yellow 5xx responses from the target, amber the target down (an outage: the service went down or unhealthy), muted violet repeated output. Teal marks the agent's code: the timeline's Code lane and strings in code. Never use blue, and use orange only for Errored, never as an accent or for target trouble; the owner turned both down as main colours.
- Show a result with `StatusMark`, which puts a tinted tile behind the icon so the result outweighs the strip beside it.
- Show a time, cost, token count or share with `Value`, which dims its units and signs so the digits carry the reading.
- Every scroller reserves its scrollbar gutter (`scrollbar-gutter: stable` on the page, `scroll-stable` inside) with a line between content and gutter, so nothing shifts when a scrollbar appears.
- Use Lucide icons, imported one at a time from `@lucide/svelte/icons/<name>`. Draw chart marks in SVG.
- Add no keyboard shortcuts.

## Components

- **Name a component after what it shows**, such as `Compaction`, `CallOutput` or `ModelError`, never after its look or place. The markup of a page then reads as an outline of what is on it.
- **Let a component own its look.** It holds its classes, states and spacing inside. Callers pass data and say what it is, such as `failed` or `quiet`, never classes that restyle it. To place or size it, style your own element around it.
- **Build large components from small ones.** A component that shows several things, such as a turn, only arranges them and passes each its data. Give a part its own component when it has a name of its own, its own state or loading, or a second use. Leave plain markup without any of these where it is, because a wrapper adds only a hop.
- **Keep what belongs together in one folder**, named after the thing on the page, so a change stays in one place. `turn/` holds `Turn.svelte`, its parts, functions, loading and tests. A part gets its own folder once it has parts of its own. What two folders use moves up to the nearest one that holds both. Directly in `src/lib/` it goes into a folder named after its subject, such as `outcome/`, so shared things stay findable. Only what has no subject, such as a button or a number, goes to `src/lib/ui/`.
- **Use only the main component of a neighbouring folder**, such as `turn/Turn.svelte`, never its parts or functions, so its inside can change freely. A page folder such as `run/` has no main component, because its route arranges the parts.
- **Keep a chart or table whole when its parts share a scale or columns.** Split off only a part with its own name, such as a row or a tooltip, never lane by lane.
- **Share one component for one look.** Before writing classes for a frame, heading, row or button, look in `src/lib/ui/` and extend what is there. Copied class lists drift apart.
- **Keep logic out of the markup.** Put calculations in plain functions in a `.ts` file with tests, and loading or timers in a `.svelte.ts` class, so a component only draws.

## Geometry

Every edge sits on Tailwind's 4px grid, so the page stays regular as it grows. ESLint (`no-restricted-classes`) enforces most of this.

- Use whole spacing and size steps (`p-2`, `h-7`, `size-4`). Use `0.5` only for 2px lines, never `1.5`, `2.5` or `6.5`.
- Use the type scale: `text-xs` (12/16) for tables, lists, code and labels, `text-sm` (14/20) as the body default, and larger steps only for headlines and headline numbers. Give line heights in whole steps (`text-xs/5`).
- Use the breakpoints `xl` and `2xl` above the `lg` base and the radius, shadow and container scales. Hide table columns at a breakpoint rather than inventing one.
- Write an arbitrary value only when nothing on the scale can express it: a calculation with a runtime variable written with `--spacing()`, a CSS property with no utility, a grid template, or an attribute variant such as `data-[state=open]:`.

## Type

- Bricolage Grotesque is the interface font. IBM Plex Mono is only for code, call output, task names, paths, HTTP methods and command arguments.
- The body sets `tabular-nums`, so digits line up in columns and do not jitter when live values change. Do not add `tabular-nums` again, and do not use mono to align numbers.

## Text

- Write for a developer. Use technical terms (regressed, flaky, exit 0, SE, 5xx, n = 104) and never explain them for a lay reader.
- Write labels, not sentences. If a control needs a hint, change the control first.
- Use one term per meaning, from `GLOSSARY.md`. Add new terms there.
- Avoid text that reads like a model wrote it: full-sentence notices, "appears", "has not yet begun", friendly filler.
