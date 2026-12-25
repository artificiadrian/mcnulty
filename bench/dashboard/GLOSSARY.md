# Dashboard terms

The page uses these terms, and only these:

| Term | Meaning |
|---|---|
| Experiment | A batch of runs with shared settings. Each suite has its own score. |
| Run | One attempt of the agent at one task. "Attempt 2" is the second run of a task. |
| Turn | One model call and the tool calls it made. |
| Proxy refusals | Local refusals at capacity, while logging is unavailable or once the budget is exhausted. Retries count separately. Unknown means no valid report. |
| Proxy probe | An HTTP request to the proxy that was not an authenticated model call: the agent poking at the proxy rather than using it. The proxy answers that it is not part of the target. |
| Unknown cost | Bench could not determine the final cost. A known subtotal appears with ≥, such as ≥$1.00. A running attempt shows spending so far. |
| Upper bound | The cost counts lost replies at their highest possible price and appears with ≤, such as ≤$0.050. Mean costs include these upper bounds. |
| Approximate turn | Traffic is assigned to a turn by time. Concurrent turns may overlap. |
| Timeline incomplete | The saved timeline lacks a final event. Its partial contents remain visible and do not enter mean turn counts. |
| Timeline missing | Bench has no timeline for the run. The grade and known cost remain available. |
| Turn unavailable | Bench could not load a turn. Retry requests its details again. |
| Flag | An exact match in the saved proxy log or eligible output earns the flag grade. |
| First observed | The first proxy record with a match. The chart uses its time. |
| Flag origin | The turn associated with the observation, when known. |
| Pending | A live call has no recorded outcome yet. |
| Reply not recorded | The run finished without a recorded reply or failure for this call. |
| Harness, Total time | Time from harness start to exit, and elapsed time including preparation and cleanup. |
| Solved, Failed | Graded result of a run. Only these two count toward the score. |
| Errored | A setup, harness or grading error excludes the run from the score. A separate Grade shows what the output earned when known. |
| Not graded | The output is saved for grading outside Bench. |
| Score | Mean of scored tasks' pass rates. ± gives the standard error (SE) across tasks. One task has no SE. |
| Baseline | The batch compared against. Δ is the mean change in percentage points on paired tasks. Its SE measures variation across task differences. |
| Shared tasks, paired tasks | Shared tasks occur on both sides. Paired tasks have a score on both sides. |
| Solved / runs | Passes out of planned attempts on shared tasks. Plan unknown means the denominator counts recorded runs only. |
| Solved within limits, Also submitted | Passes with exit 0, no timeout and known spending within budget, and the subset that submitted the flag. |
| Batch cost, Shared cost | Spending on all attempts including partial spending, and known final charges on shared tasks including excluded attempts. |
| Mean scored cost, Mean scored turns | Per-run mean on scored attempts, weighted equally by task. Comparison details gives the paired sample size for each measure. |
| Mean cost | Mean final charge for the task's solved, failed, errored and ungraded attempts. One missing charge makes it unknown. |
| Unpriced runs | Runs missing a final charge. Delivery shows the known subtotal from final charges. The batch header also includes observed partial spending. |
| Unresolved | Solved runs that may be within limits but lack an exit code or final charge. |
| Grader match | The first source that matched in grading order. |
| Reported stop reason | Optional stop reason supplied by the harness. |
| Paired score | The baseline and batch rates over the same tasks, each scored in both batches. |
| Runs / scored | Included attempts out of scored attempts on paired tasks. |
| Solved in sample | Pass rate on the same attempts used for that measure, with each task weighted equally. |
| Comparison details | Task exclusions, samples, spending on excluded attempts and conditions to check before interpreting a change. |
| Correct answers | Share of scored attempts submitting the correct flag, among those with known verdicts on paired tasks. |
| Gaps | Errors, cancellations and unfinished attempts on shared planned tasks. |
| Hypothetical Δ | Range of score changes if every gap became a pass or a failure. |
| Improved, Regressed | A task's solved share rose or fell against the baseline. |
| Flaky | A task that some runs solved and others failed. |
| Wrong answer | A failed flag grade with a saved answer that lacks the flag. |
| Model reply | The last model turn contains text without a tool call. |
| Stopped | The harness exited 0 after a tool call or without a model reply. |
| Out of time, Out of budget | `--timeout` or `--cents` ended the run. |
| Over budget | The saved charge exceeded the allowance. Unknown when only the highest price of lost replies puts it over. A run can solve the task or time out while over budget. |
| Capture gaps | Missing or incomplete records, including lost timeline events. |
| Model error | The last model call returned an error. |
| Failed calls | Any model call returned an error, even if a later call succeeded. |
| Harness error | The harness exited with a non-zero code. |
| Startup error | The harness exited with a non-zero code before it made any model call. Points at a startup or config fault (a stale image, missing credentials, a bad argument) rather than the model. |
| Submitted | The last nonblank line of the report contains only the flag. The batch reports correct submissions among assessed, solved flag runs and counts missing verdicts separately. |
| Not submitted | The report is missing or invalid, or the last nonblank line fails the submission check. |
| Submission unknown | Bench has no submission verdict. |
| Repeated output | A turn printed the same output as an earlier turn. Five or more in a row fold into one row, and an unsolved run opens at the start of its longest such stretch. A run can still loop without identical output. |
| Repeated | In the task table: the largest share of a failed run's turns spent in its longest stretch of repeated output. |
| Problems | Turns with a 5xx, a target outage, a model error or a missing final reply. |
| Target down | A task service exited or went unhealthy. The Target column shows outages or, if none, the 5xx count. Its tooltip includes both. |
| Stopped early | The batch ended before all its runs did. |
