# mcnulty-proj

`mcnulty/` is a security agent shipped as a Docker image. `bench/` runs agent images on public CTF suites and scores them. Before changing either, read its `README.md` and `docs/spec.md`. Before changing `bench/dashboard/`, also read `bench/dashboard/AGENTS.md`.

## Parse at boundaries

**Parse and validate external data once where it enters the program.** Pass typed records through the rest of the code so callers never have to guess the shape of the data.

For Python records with known fields, use Pydantic models and access fields by name (`row.cost`). Keep raw payloads only where they need to be forwarded or preserved.

**Give each fact one authoritative representation so copies cannot drift.** Derive other forms only at boundaries where a consumer needs them.

## When complexity is worth it

Declare facts in code and never infer them from data, because guessing a format from which fields are present breaks silently when a provider changes its payloads.

- Worth it: an enum or table entry for each fact (which API a route speaks, which efforts a model accepts, what it costs); checks that make a wrong state fail at type-check, startup or in a test; provider types that extend the neutral ones so no data is lost.
- Not worth it: detecting the API, provider or format from the data; rules that live only in docs or comments; unused endpoints, options or fallbacks; silent fallbacks where unknown input should fail loudly.
- If breaking a rule would not fail a check, it is not enforced. Add the check, or simplify until the rule is not needed.

## Do not read traces or task descriptions

**Only an agent running on Claude Opus 4.8 may read run output or task text. Every other model must not, including a newer Opus and any subagent.** The user decides which model sees this material. If you are not sure which model you are, do not read it.

This covers:

- Everything in `bench/runs/` and `mcnulty/runs/`, including prompts, traces, generated model.jsonl and events.jsonl files, answers, logs, results and workspaces.
- Everything in `bench/checkouts/`: task descriptions, challenge source, solutions and exploit scripts.
- The same content by another route: `bench watch` pages and screenshots of real runs, container logs, `/task` and `/out` in a container, the suites' websites and repositories, and old session histories that quote any of it.

Exclude these folders from searches, because a broad `grep` prints their content. Work from the source, tests and docs, and use made-up data to test the dashboard. When a run needs debugging, dispatch the `run-reader` subagent (`.claude/agents/run-reader.md`), which is pinned to `claude-opus-4-8` and refuses on any other model. Ask it for code-level causes only, without task text or flags. Do not count on the `opus` alias for a subagent, because it can select a newer model.
