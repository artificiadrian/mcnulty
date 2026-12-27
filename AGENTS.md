# mcnulty-proj

`mcnulty/` ships a security agent as a Docker image. `bench/` runs and scores agent images. Before changing either project, read its `README.md`. Then read the file for the part you change:

- A helper, tool, result, error or prompt that McNulty's model sees: `mcnulty/AGENTS.md`.
- The model proxy, the package gateway or the image contract: `bench/HARNESS.md`.
- A suite: `bench/SUITES.md`.
- Grading, capture or comparison: `bench/METHOD.md`.
- `bench/dashboard/`: `bench/dashboard/AGENTS.md`.

## Building features

**Let subagents build features, so the main session keeps room for decisions.** First write the spec with the interfaces the parts share. Then give each agent its own files, and run agents side by side only when their files don't overlap. The main session reviews the diff, runs the full checks and commits.

## Checks and specs

- The full checks are `./check` and, after `docker build -t mcnulty:local mcnulty`, `./check docker`. They use simulated model replies, so neither costs money.
- Specs and reports go into `docs/`, `mcnulty/docs/` or `bench/docs/`. Git ignores these folders, so give an agent in another worktree the absolute path.

## Data and boundaries

- **Parse and validate external data once at the boundary.** That includes arguments, environment variables, files and replies. Use Pydantic for known Python record shapes. Past the boundary, pass only parsed, immutable, precisely typed records and read named fields. Use an enum for a fixed set of choices, never a plain string that later code checks again. Keep raw payloads only for forwarding or preservation.
- **Give each fact one authoritative representation.** Derive other forms only at consumer boundaries. Declare providers, routes, formats, model capabilities and prices explicitly. Never guess from payload shape or silently accept unknown formats. Extend neutral types to preserve provider details.
- **Make illegal states unrepresentable.** Model alternatives as unions of immutable records, each with only the fields valid for that case. Give distinct operations precise return types so callers can rely on what they request.

## Information flow

- **Look things up once, at the entry point, and pass the result down.** `main` reads arguments, the environment and registries such as `PROVIDERS`, and turns names into records. Everything below receives those records as arguments. A function's signature then shows all it depends on.
- **Records are plain data.** They hold the records they refer to, such as `selection.provider`, never a name to look up later. A record, property or validator never reads a registry, the environment or other global state, and its module never imports a registry.
- **One field per thing.** Never store or expose both a record and its name or ID. Derive the name from the record, as in `provider.name`.
- **Keep provider details in the provider's folder.** Its facts, prices, SDK client and SDK errors live there. Outside it, code sees only the shared types. Each SDK is an optional extra of `mcnulty`, so reading prices never needs one.

## Functional design

- **Keep domain data immutable, including nested collections.** Compose small, pure functions that return new values. Let the calling code show the order of operations.
- Give each effect or mutable resource one owner. Its interface must enforce ordering, synchronization and cleanup so callers cannot skip a required step.
- Add only what has a consumer. Enforce each invariant through types, startup checks or tests, or simplify until the rule is unnecessary.

## Restricted data

**Only Claude Opus 4.8 (`claude-opus-4-8`) may read run output or task text.** This applies to every agent, including subagents. Newer models and uncertain identities have no access.

- Exclude `runs/`, `bench/runs/`, `mcnulty/runs/`, `bench/checkouts/` and the private task repository named in `bench/private.json` from searches. Their entire contents are restricted, including traces, workspaces, challenge source and solutions.
- The same restriction covers real `bench watch` pages and screenshots, container logs, container paths `/task` and `/out`, suite sites and repositories, and histories quoting this material.
- It also covers run diagnoses in `docs/`, `bench/docs/` and `mcnulty/docs/`, the backups and archives in these folders, and the demo task in `bench/src/bench/suites/demo.py` and `demo_app/`. Search the three docs folders by file name first, and open specs only.
- Do not run `agents-md check` from the root or `bench/`, because it reads `bench/checkouts/`.

Otherwise use source, docs, tests and synthetic dashboard data. For run debugging, dispatch `run-reader` (`.claude/agents/run-reader.md`). It checks the exact model ID. The `opus` alias can select another model. Request code-level causes only, without task text or flags.
