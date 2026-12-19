# Evidence and dashboard quality

Make the saved evidence, score and dashboard agree. Preserve the current exact-match grading policy, eligibility, budgets, deadlines for the harness, public commands, input validation, isolation and supported desktop layout. Use synthetic data only. No live calls, real tasks, extra dependencies or automatic assessment of private reasoning.

## Acceptance

- [x] A stalled reader cannot change a finalized log, replay cursor or timeline. Shutdown remains bounded. A missed suffix is replayed only after validation with memory bounded by individual rows and pending identities.
- [x] Exact matches span scan chunks without following links. Missing, incorrect and correct answers are distinguishable from unavailable evidence. A file-only solve shows no invented observation time or turn. The run continues normally. Explanation quality stays separate and unreviewed without explicit review against a public rubric.
- [x] The first observation survives unsupported detail, refusal-only evidence, competing origins, replays and reverse settlements. Preserve source, observation time, settled subtotal and uncertainty separately from final cost, harness time and origin. Only use reliable attribution.
- [x] Preserve zero, pending and unknown charges through capture, reporting, the UI and standalone interruptions. Keep verified rejections free. Name price components and test independent arithmetic.
- [x] Show the earned grade separately from execution and submission. A model message cannot prove a wrong answer. Plot observations at their recorded time. Preserve revision consistency, keyboard access, sort semantics and shared value formatting.
- [x] Reject duplicate attempts. Report paired rates, exclusions and usage sample sizes. Identify differing settings, runtime, mixed images and verified suite revisions. Use observed model identities only. Keep equal task weights and existing denominators.
- [x] Short Docker setup calls have deadlines. Manual cleanup checks ownership and reports failures. Measure scaled concurrent request memory before deciding on a byte budget.
- [x] Check shared immutable data, guidance and stale documentation. Avoid speculative abstractions. Record choices and any remaining limits.
- [x] Runtime tests exercise this checkout with an isolated image ID so another branch’s local tag cannot change the result.
- [x] Review and fix round one, focused on correctness and data integrity.
- [x] Review and fix round two, focused on concurrency, resource use and boundary cases.
- [x] Review and fix round three, focused on usability, simplicity and regressions.

## Verification

Record the evidence and commit for each step. Check focused regressions, then Ruff, formatting, basedpyright and offline pytest for affected projects, synthetic client contract, packaged proxy, bursts and memory probes. Run dashboard checks, lint, tests and build. Inspect synthetic screenshots at 1024 and 1440 pixels. Keep review reports in the audit directory. Add cases as discoveries warrant them.

## Evidence at cca511f

| Requirement | Main commits and checks |
|---|---|
| Final ownership and replay | c2ce1c9, 66d9694 and 7f2ebe7. Tested interruption before and during a row, delayed release, invalid late rows, reverse settlements and large inputs. Shutdown assumes responsive local storage. Ledger validation retains pending identities. Projection also keeps fixed-size keys per distinct call and output. |
| Submission and observation | 41bf782, faab8a5, 3f2ef4b and 18b6f13. Checked split matches, links, missing and mistyped answers, file-only grades, ambiguous origins, refusal, replay and late replies. Documented a separate manual review rubric. |
| Money and immutable facts | faab8a5, b4ad763, fff4d97 and cc0bbe8. Checked independent price calculations, interrupted calls, immutable inputs and scores. Updated maintained guidance in both READMEs. |
| Dashboard | 3f2ef4b, 18b6f13, 630c8d2 and cca511f. Checked revision changes, verdicts, unknown counts, timing, focus, sort direction and marker targets with synthetic tests and Firefox. |
| Comparison | 7e3fd96, fff4d97, 66d9694, 7f2ebe7 and e66d1d8. Checked duplicate addresses and revisions, extra tasks, missing usage, differing conditions, observed models and malformed saved records. |
| Docker and proxy | 427b0a0, 692c641, a022e0e and ac8286a. Checked timeouts, ownership, local build isolation, image changes, disconnects, bursts and memory. Kept existing admission limits after scaled tests. |
| Round one | 66d9694, cc0bbe8 and a022e0e. Corrected replay, attribution, charges and test image selection. |
| Round two | 7f2ebe7, 630c8d2 and ac8286a. Corrected partial publication, live clocks, memory retention, input validation and image selection. |
| Round three | e66d1d8 and cca511f. Corrected elapsed time, validation, cost formatting, missing denominators and chart navigation. |

Ruff, formatting, basedpyright, dashboard diagnostics, lint and build passed. Passing tests comprised 14 catalog, 158 McNulty, 408 Bench, 92 dashboard, 3 client contract and 16 packaged proxy, burst and memory cases. Inspected 12 synthetic screenshots at 1024 and 1440 pixels. Repeated fixed-size rows from 100 to 10,000 used less than 300,000 peak traced bytes for validation and replay without pending calls. Full reports and screenshots are in the local audit directory under docs/2026-12-19-main-audit/implementation.
