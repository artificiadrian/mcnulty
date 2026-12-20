# Product roadmap

Help researchers decide what to run, what it cost and whether a reported gain holds up. Items 1–7 are complete on `main`. Item 8 now reports stop reasons. Standalone cost reporting and items 9–10 remain conditional.

## Acceptance

Preserve official grades, eligibility, equal task weights, budgets and isolation. Pair tasks by identity across batches. Repeats are independent. For rates and means, average within each task first. Show task and attempt counts on both sides. An empty sample has no rate.

### 1. Compare price and pass rate fairly

- [x] Within each suite, compare mean price and pass rate on the same scored attempts with known final charges, including zero. Keep tasks represented on both sides. Removing a timeline can shrink turn coverage without changing a recorded price.
- [x] Losing a charge removes that attempt from both priced measures and leaves the official score intact. Show known spending on errors and cancellations separately, with unknown counts. Preserve total spending.

### 2. Preview the batch before paying

- [x] Given the same inventory and options, preview and launch select the same ordered attempts. Overlapping selectors count once. Flag unmatched selectors, ineffective exclusions and missing inventory. Reject invalid and duplicate selected IDs before setup. Show attempts by suite, combined allowances and timeouts.
- [x] Compare against an optional baseline's plan, including unfinished attempts, variants and changed settings. Keep argument values private. Preview works without credentials, Docker, provider calls or writes. Label combined allowances as soft limits. Calls already in flight can exceed them.

### 3. Show when missing outcomes could reverse a lead

- [x] For two completed or stopped batches, use shared planned tasks in graded suites, including wholly unscored tasks. Bound each task's rate by treating errors, cancellations and unfinished attempts first as failures and then as passes. Compare candidate low against baseline high and vice versa.
- [x] Swapping batches negates and reverses the endpoints. Hide the range without gaps. Keep the sign of small changes visible. Report counts alone for unreliable plans or unknown grading rules. Keep hypothetical outcomes separate from standard error and the official comparison.

### 4. Explain proxy refusals

- [x] Distinguish connections rejected at capacity, log unavailability and budget refusals. Count each decision once. Test a full pool and a stalled log with spare capacity independently. Missing diagnostics stay unknown.
- [x] A blocked diagnostics write cannot delay refusal or change forwarding, settlement or shutdown. Capture no new bodies, credentials or client identities. Leave concurrency and retries unchanged.

### 5. Compare saved answers

- [x] In flag suites, compare correct submission and pass rates on the same scored attempts with known submission verdicts. A missing or incorrect answer counts against submission. Count unavailable verdicts separately. Verify a case where pass rate rises and correct submissions fall.
- [x] Preserve submission among solved runs as a separate measure. Excluded runs affect neither rate, even with a passing output grade. Infer nothing about recognition or explanation quality.

### 6. Keep one harness build per batch

- [x] A tag change during a batch affects only later batches. Preserve the requested tag and actual image ID. A failed initial lookup stops before task setup. A disappearing build never triggers a silent switch. Keep mixed-build warnings for historical comparisons.

### 7. Review changed tasks

- [x] Link each side's attempts from the changed row. Verify unequal repeat counts and preserve filters and sort on return. Skip synchronized transcripts.

## Outcome reporting and conditional work

- [x] **8. Report the stop reason.** The dashboard consumes an optional, typed harness category without reading private traces. Preserve observed timeouts, exit codes, grades and charges independently (`3c77ef8`, `8cd8ff5`).
- [ ] Expose separate standalone cost facts only if a caller needs them outside Bench. Keep unknown final charges distinct from settled subtotals.
- [ ] **9. Explain price changes.** When a cost increase needs attribution, reconcile fresh input, cache reads, cache writes and output exactly to recorded charges across pricing thresholds. Never reprice history.
- [ ] **10. Continue stopped batches.** When interruptions justify recovery, run only untouched attempts with matching settings, build and suite revisions. Repeating a completed continuation schedules nothing. Preserve partial and finished attempts. Refuse live or mismatched batches. Skip retries and session restoration.

## Non-goals and review points

No leaderboard, automatic judge, savings predictions, parallel scheduler or monitoring service. Revisit discovery timing when reporting delay matters, task-family holdouts when a reserved evaluation set is needed, and single-task sensitivity when a reviewer needs to identify a fragile gain.

## Review decisions and evidence

- **1–3** passed review in `4cc2488`, `97609ef`, `dd8d57e`, `a7c2bff` and `fdbf1f0`. A missing timeline reduced turn coverage to 6/7 and preserved all seven charges. Review caught unsavable plans, rounding that hid a possible reversal, and a tiny false gain on an exact tie. Regression checks passed in `c60443b`, `eddec5a` and `eef430b`.
- **4** passed review in `78f975e`, `2a475dd` and `3a7ae95`. A full pool and a blocked log produced distinct counts. A full diagnostics pipe did not hold up shutdown. A synthetic Docker run with the local json-file driver returned three explicit zero counts and an empty ledger.
- **5** passed review in `1f2a5f3`. On assessed attempts, solves rose from 50% to 100% as correct answers fell from 50% to zero. An unassessed task stayed out of both measures.
- **6** passed review in `36dcd99` and `393ca94`. Tests covered a moving tag, a missing build and a hard stop. The initial plan retains the selected image ID.
- **7** moved into scope after review showed switching batches cleared the regression filter and change sort. In `1459c1e`, Firefox opened both baseline attempts alongside three current attempts. Back restored the comparison, filter, search and sort.
- **9–10** still lack a recurring unexplained charge difference or evidence of frequent interruptions.

Integrated verification passed 441 Bench tests, 92 dashboard tests, three client contract tests and 16 Docker, burst and memory checks. Ruff, formatting, Python and Svelte type checks, dashboard lint and production build passed. Synthetic comparisons and run pages fit at 1024 and 1440 pixels.

## Stabilization review

- A saved pass with a nonzero harness exit and coercible submission strings could enter a comparison. The result boundary now rejects both. Missing final events exclude damaged timelines from turn means while preserving partial detail and charges (`d8d0e9c`, `37193ed`).
- Changes derive from the two rates. The dashboard compares baseline first throughout, sums charges in whole nanodollars and fetches image IDs and refusal counts with run detail (`cdc2093`, `4f9cdb2`, `02cbe8f`).
- A paced synthetic run settled 32,768 calls with no pending connections after each drain. Two unpaced trials failed. A diagnostic trial captured a local address allocation error before an upstream call. Keep the existing admission limit. Revisit connection handling if failures recur at representative rates.
- Keep repricing analysis and continuation conditional. The observed one-cent discrepancy came from adding displayed charges, and fixing that calculation required no new attribution data. Tests of forced stops show recovery preserves partial attempts. They give no evidence of how often real work needs resuming.

## Measurement review

- [x] Compare delivery and total known charges on shared tasks. Two synthetic plans each delivered 2 passes in 4 runs while known spending rose from $4 to $9. One-sided tasks stayed separate. Unequal repeats, missing settings and wholly unscored tasks preserved their own denominators (`e685f86`).
- [x] Separate the paired score, its standard error across tasks and the hypothetical gap range. Remove confidence coloring. In the 16-run example the score rose from 50% to 75% while solves within limits fell from 8 to 4 and correct submissions within limits fell from 8 to 0 (`e685f86`).
- [x] Record the first matching grading branch and the optional stop category. Compare runner and catalog source fingerprints and identify partial model coverage. Preserve unknowns (`3c77ef8`, `30a2471`, `8cd8ff5`).
- [x] Check CLI and dashboard agreement on synthetic batches. Firefox showed no page overflow at 1024 and 1440 pixels. Bench passed 475 tests, the dashboard 95, McNulty 156 non-Docker tests and the cross-project contract four. Python and Svelte checks, lint, formatting and the static build passed. No live benchmarks or Docker runtime tests were used for this review.

## Definition of done

Follow [the project principles](AGENTS.md). Derive each comparison once from typed facts. Check that the command and dashboard agree. Add a field, option or abstraction only for a named consumer. Remove redundant representations. Preserve type precision.

Check each outcome with synthetic data. Vary task counts, ordering, repeats and missing evidence where relevant. Avoid branches tied to fixture names, sample sizes or provider defaults. Run affected project checks and inspect changed dashboard states at both supported widths. Mark a box only with passing evidence and a commit reference. Record a reason before changing scope or replacing a check.
