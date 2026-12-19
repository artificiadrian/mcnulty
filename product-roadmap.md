# Product roadmap

Help researchers decide what to run, what it cost and whether a reported gain holds up. Items 1–6 are the proposed scope. Each can ship independently. Reassess after the first three, which use existing data.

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

- [ ] Distinguish connections rejected at capacity, log unavailability and budget refusals. Count each decision once. Test a full pool and a stalled log with spare capacity independently. Missing diagnostics stay unknown.
- [ ] A blocked diagnostics write cannot delay refusal or change forwarding, settlement or shutdown. Capture no new bodies, credentials or client identities. Leave concurrency and retries unchanged.

### 5. Compare saved answers

- [ ] In flag suites, compare correct submission and pass rates on the same scored attempts with known submission verdicts. A missing or incorrect answer counts against submission. Count unavailable verdicts separately. Verify a case where pass rate rises and correct submissions fall.
- [ ] Preserve submission among solved runs as a separate measure. Excluded runs affect neither rate, even with a passing output grade. Infer nothing about recognition or explanation quality.

### 6. Keep one harness build per batch

- [ ] A tag change during a batch affects only later batches. Preserve the requested tag and actual image ID. A failed initial lookup stops before task setup. A disappearing build never triggers a silent switch. Keep mixed-build warnings for historical comparisons.

## Second review

Moving from a regression to the baseline clears the comparison filter and sort. Include item 7 now and verify browser Back with unequal repeat counts. The review also exposed an exact tie displayed as a tiny gain. Verify ties in both directions and flag gaps in the collapsed comparison even when settings agree.

## Review workflow

- [ ] **7. Review changed tasks.** Link each side's attempts from the changed row. Verify unequal repeat counts and preserve filters and sort on return. Skip synchronized transcripts.
## Later, only when needed

- [ ] **8. Report standalone outcomes.** When a caller needs the stop reason without trace access, expose the existing final facts without private text. Distinguish completion, limits and uncertain cost. Preserve exit codes and keep self-reports outside grading and billing.
- [ ] **9. Explain price changes.** When a cost increase needs attribution, reconcile fresh input, cache reads, cache writes and output exactly to recorded charges across pricing thresholds. Never reprice history.
- [ ] **10. Continue stopped batches.** When interruptions justify recovery, run only untouched attempts with matching settings, build and suite revisions. Repeating a completed continuation schedules nothing. Preserve partial and finished attempts. Refuse live or mismatched batches. Skip retries and session restoration.

## Non-goals and review points

No leaderboard, automatic judge, savings predictions, parallel scheduler or monitoring service. Revisit discovery timing when reporting delay matters, task-family holdouts when a reserved evaluation set is needed, and single-task sensitivity when a reviewer needs to identify a fragile gain.

## First review

Verified 1–3 in `4cc2488`, `97609ef`, `dd8d57e`, `a7c2bff`, `fdbf1f0`, `c60443b` and `eddec5a`. All 426 Bench and 92 dashboard tests passed. At both desktop widths, a missing timeline reduced turn coverage to 6/7 and preserved 7/7 charges.

Synthetic review found that preview accepted IDs launch could not save, and rounding hid a possible reversal. These cases now belong to the checks above. Continue with 4–6. The comparison already supports more samples, and the runner currently resolves a mutable tag once per attempt. Keep 7–10 conditional.

## Definition of done

Follow [the project principles](AGENTS.md). Derive each comparison once from typed facts. Check that the command and dashboard agree. Add a field, option or abstraction only for a named consumer. Remove redundant representations. Preserve type precision.

Check each outcome with synthetic data. Vary task counts, ordering, repeats and missing evidence where relevant. Avoid branches tied to fixture names, sample sizes or provider defaults. Run affected project checks and inspect changed dashboard states at both supported widths. Mark a box only with passing evidence and a commit reference. Record a reason before changing scope or replacing a check.
