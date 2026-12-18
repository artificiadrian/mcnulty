# Simpler code with feature parity

Keep public behavior, CLI and saved formats, scores, dashboard display, credential isolation, concurrency bounds, spending accuracy and failure handling. Keep or strengthen static types, Pydantic boundaries and tests. Prefer one representation and direct calls. Do not trade clarity or safety for line count. No new dependencies, real data, paid calls, deployment or pushes.

- [x] Keep accounting separate from ordered writes. Preserve stalls, errors, shutdown and memory bounds.
- [x] Share Docker command policy across captured, discarded and streamed output with distinct failure rules.
- [x] Publish one ordered list throughout a batch, including interruptions and repeats.
- [x] Preserve named dashboard records through lookups. Keep cache freshness, independent limits and summary-only scans.
- [x] Share the dashboard failure rule while preserving each filter and label.
- [x] Remove test-only production interfaces without weakening assertions.

After these changes, complete five rounds. In each, five fresh reviewers examine the whole repository from distinct perspectives. Save their reports with the original audit. Verify findings against current code, implement supported in-scope improvements and record reasons for exclusions. Commit checked changes and tell the user what changed each round.

- [x] Round 1 — 1a0a3ae, 867a3aa and 60aee44 passed 152 agent, 290 Bench, 15 burst and contract, and 82 dashboard tests, plus static checks and the dashboard build.
- [x] Round 2 — 9a0c567, c6a53ff, 2d2314d and eb861c4 passed static checks, 291 Bench, 14 catalog, 15 burst and contract, and 82 dashboard tests, plus the dashboard build.
- [x] Round 3 — 9ed589c, ac19cad, 35ed09a and the shared dashboard schemas passed 152 agent, 294 Bench and 84 dashboard tests, static checks and the dashboard build.
- [x] Round 4 — c030663, fd8b0ea, 521036a, 339e195 and single-pass selection passed 298 Bench and 84 dashboard tests, 136 focused cases including bursts, static checks and the dashboard build.
- [x] Round 5 — c77e469, 6f50c3d and bounded request previews passed static checks, 300 Bench and 85 dashboard tests, the build and 18 contract, isolated image, burst and memory cases.

Check each affected behavior with synthetic data. Use Ruff, basedpyright, pytest, cross-project contracts, isolated image, burst and memory checks plus dashboard checks, build and synthetic screenshots. Preserve the source restrictions in AGENTS.md. Record check evidence and any limitations before retiring this file.
