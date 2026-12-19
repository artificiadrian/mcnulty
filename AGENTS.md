# mcnulty-proj

`mcnulty/` ships a security agent as a Docker image. `bench/` runs and scores agent images. Before changing either project, read its `README.md` and `docs/spec.md`. In linked worktrees, look for missing local specs in the primary checkout. Before changing `bench/dashboard/`, also read `bench/dashboard/AGENTS.md`.

## Data and boundaries

- **Parse and validate external data once at the boundary.** Use Pydantic for known Python record shapes. Pass typed records and read named fields. Keep raw payloads only for forwarding or preservation.
- **Give each fact one authoritative representation.** Derive other forms only at consumer boundaries. Declare providers, routes, formats, model capabilities and prices explicitly. Never guess from payload shape or silently accept unknown formats. Extend neutral types to preserve provider details.
- **Make illegal states unrepresentable.** Model alternatives as unions of immutable records, each with only the fields valid for that case. Give distinct operations precise return types so callers can rely on what they request.

## Functional design

- **Keep domain data immutable, including nested collections.** Compose small, pure functions that return new values. Let the calling code show the order of operations.
- Give each effect or mutable resource one owner. Its interface must enforce ordering, synchronization and cleanup so callers cannot skip a required step.
- Add only what has a consumer. Enforce each invariant through types, startup checks or tests, or simplify until the rule is unnecessary.

## Restricted data

**Only Claude Opus 4.8 (`claude-opus-4-8`) may read run output or task text.** This applies to every agent, including subagents. Newer models and uncertain identities have no access.

- Exclude `bench/runs/`, `mcnulty/runs/` and `bench/checkouts/` from searches. Their entire contents are restricted, including traces, workspaces, challenge source and solutions.
- The same restriction covers real `bench watch` pages and screenshots, container logs, container paths `/task` and `/out`, suite sites and repositories, and histories quoting this material.

Use source, docs, tests and synthetic dashboard data. For run debugging, dispatch `run-reader` (`.claude/agents/run-reader.md`). It checks the exact model ID. The `opus` alias can select another model. Request code-level causes only, without task text or flags.
