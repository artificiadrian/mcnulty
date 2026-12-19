# Functional design on main

Simplify Bench’s proxy, dashboard reader and runner. Preserve CLI and HTTP behavior, saved formats, ordering, scoring, credential isolation and existing resource limits. Keep static types and Pydantic validation. Use synthetic data only. No new dependencies, migrations or live calls.

## Acceptance

- [x] **Model identity.** Replace the positional `ModelKey` with immutable named fields. Distinguish path and model at the boundary so swapping them fails type checking. Match provider, API, path, model and request ID without retaining projected bodies. Test mismatches, reverse replies and replay cuts.
- [ ] **Cache interface.** Summary reads return a digest. Detail reads guarantee a story and its matching digest. No mode flag or optional story. Turn and body lookups still check membership and revision without building display rows.
- [ ] **Cache versions.** Compare a simpler version-based cache with the current reader. Keep one version per path, at most 4,096 summaries and eight full stories. Scans never populate or displace full stories for unchanged files. Test eviction, replacement, concurrent reads, changes during parsing, live fragments becoming final and recovery after transient errors. Never publish failed or stale reads.
- [x] **Proxy accounting.** Admission, refusal and settlement own ordering and synchronization. Callers cannot bypass logging or select a wait policy. Keep slow writes outside the decision lock. Verify bounded admission, broken logs, shutdown and settlement of in-flight charges past the soft cap.
- [x] **Proxy replies.** Use a union of four immutable records. Success requires usage and a charge. Rejection and failure before sending cost zero. Ambiguous failures block further admissions. Check retry headers, redaction, costs and saved rows for every case.
- [ ] **Composition.** Make `forward()` and `run_task()` read as ordered calls to focused functions that transform immutable values. Keep effects with their owners. Give each function only the inputs it needs. Test partial setup, timeouts, repeated cancellation, evidence loss and cleanup failure. Preserve grades and unknown costs.

## Evidence

- `4719ee1` passed Ruff, basedpyright and 124 focused tests. Swapping the two fields in a separate type-check probe failed on both arguments as expected.

- `5ba9979` passed Ruff, basedpyright and 78 proxy tests, including stalled and broken refusal writes.

- `77d33bc` passed Ruff, basedpyright and 78 proxy tests. Charge and usage are derived from the reply variant when saving each response.
- `bf601e0` keeps setup and teardown under one lock. The runner worktree passed Ruff, basedpyright and 302 tests. Two new cases also passed on the original code.

## Verification

Record the check and commit for each completed item. If a design adds complexity, compare alternatives against the same guarantees and record the decision. Add newly discovered cases here.

Run Ruff, basedpyright and offline pytest for affected projects, plus `test_contract.py` and Bench’s proxy image, burst and memory probes. Verify the dashboard API fixture. Follow `bench/dashboard/AGENTS.md` for client changes.
