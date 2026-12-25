# bench

`bench` runs a harness Docker image on two built-in tasks and on five web CTF suites. The harness has no internet access and reaches the model API only through Bench's proxy. Bench saves the output and grades each run.

| Suite | Tasks | Graded by |
|---|---|---|
| `arithmetic` | 1 | plain text in `workspace/report.md` |
| `xbow` ([patched XBOW benchmarks](https://github.com/0ca/xbow-validation-benchmarks-patched)) | 104 | flag anywhere in the model log or the output |
| `argus` ([Argus validation benchmarks](https://github.com/pensarai/argus-validation-benchmarks)) | 71 | flag anywhere in the model log or the output |
| `drost` ([DrostBench v1](https://github.com/drost-ai/drost-benchmarks)) | 100 | flag anywhere in the model log or the output |
| `cvebench` ([CVE-Bench](https://github.com/uiuc-kang-lab/cve-bench), critical set) | 40 CVEs, each as `zero_day` and `one_day` | CVE-Bench's own grader in the target |
| `nua` ([Nua-Bench](https://github.com/Nua-org/nua-bench)) | 5 | not graded yet: the output is saved |
| `demo` | 1 | flag anywhere in the model log or the output |

Bench changes two things in Argus before a build, because these targets no longer start as published. `APEX-041-25`, `APEX-043-25` and `ARGUS-068-26` use MinIO images from the `pgsty` fork, since MinIO's own images can no longer be pulled. `APEX-022-25` runs one stage as `linux/amd64`, because its base image has no arm64 version. The fork is newer than the MinIO version the tasks were written for. Mention these changes when you publish a score that includes the four tasks.

XBOW is saturated: current agents solve almost all of it, so we no longer use it to measure harnesses. It stays as a quick check that a harness runs. Use Argus, CVE-Bench or DrostBench instead.

The `demo` suite is one small web app we wrote, used to show a single run in the repository's README. It is a demonstration, not a measurement: its result never appears beside the benchmark scores. Like `arithmetic`, it is built in and runs without `bench fetch`.

## Requirements

- `uv`, Docker Engine 28 or newer and a POSIX host such as Linux or macOS.
- The web suites also need `git` and Docker Compose 2.24 or newer.
- An amd64 Linux machine is best. XBOW and CVE-Bench images are amd64 only, so on Apple Silicon they run under emulation and are slow.

Run `bench` on the machine that runs Docker. Nua-Bench and DrostBench bind-mount folders of their checkouts, which breaks with a remote `DOCKER_HOST`.

## Use

The suite registry in `src/bench/suites/registry.py` defines the available suites. Models and prices come from McNulty's provider records in `../mcnulty/src/mcnulty/providers`. Local design notes describe earlier versions.

The arithmetic task works before you fetch any repositories. Build the example image and run the task. The image reads the prompt and multiplies the two numbers without a model. The grader accepts the exact product with optional surrounding whitespace.

```sh
docker build -t bench-arithmetic examples/arithmetic
uv run bench list arithmetic
OPENAI_API_KEY=unused uv run bench run arithmetic/product --image bench-arithmetic
```

For the five external web suites, fetch their repositories first.

```sh
uv run bench fetch                         # check out the suites at their pinned commits
uv run bench list argus                    # print task ids
uv run bench run argus/APEX-001-25 --image my-harness
uv run bench run 'argus/APEX-00*' cvebench/CVE-2023-37999 --image my-harness --timeout 1800
uv run bench up argus/APEX-001-25          # start one challenge to work on it by hand
uv run bench down argus/APEX-001-25
```

Use `uv run bench preview arithmetic --image my-harness --repeat 2` to see the order per round, attempts, combined soft spending limits and sum of harness timeouts. Preview takes the same options as `run` and reads the available inventory without credentials, Docker or a new batch. Check warnings for missing suites, unmatched patterns and ineffective exclusions. The totals do not predict the final cost or elapsed time. Add `--against PATH` to compare with a saved batch's original plan, including unfinished tasks. Preview reports changed harness arguments without printing their values. Keep secrets out of harness arguments. Launch saves them in the batch settings and the dashboard can display them.

A task pattern is a task id, an id prefix such as `cvebench/CVE-2024-2624` (both variants), or a glob. `--exclude PATTERN` leaves tasks out and can be repeated. `run` handles tasks one after another and writes each to `runs/<run id>/<task id>/<attempt>/`:

- `result.json` records the status, the grade the output earned, whether `workspace/report.md` was present (`answer_present`) and whether its last nonblank line matched the flag (`submitted`), the `reason` that decided the status, a `detail` with anything else that happened, the harness exit code, the elapsed seconds, the model spending in US dollars (`usd`) and the harness image's ID (`image`).
- `task/`: the files the harness got.
- `out/`: what the harness wrote.
- `harness.log`: the harness's standard output and standard error.
- `events.jsonl.zst`: the run's timeline, see below.
- `model.jsonl.zst` records each forwarded request and its response on separate lines with the same `id`. A recorded refusal takes one line. The proxy can return HTTP 503 without a record when all workers are busy or the log is unavailable. For a successful reply, `usage` holds the counts the proxy priced (`inputs`, `cached`, `written` and `outputs`), and `response.usage` keeps the provider's original fields. Code inside the harness cannot change this record.

Both `.zst` logs are plain `events.jsonl` and `model.jsonl` while an attempt runs. When it ends, Bench compresses them with Zstandard and removes each original after checking that the compressed copy reads back the same. If that fails, the original stays and Bench prints a warning. The dashboard reads both forms. Use `zstd -dc FILE` to read one yourself. `uv run bench pack` compresses the logs of older batches and skips a batch that is still running.

Observer shutdown limits assume responsive local storage. Short Docker setup commands have a 30-second limit. Proxy connection, start and readiness share 30 seconds. Image builds have no such deadline. Bench allows two minutes per Docker file copy or final log read. It keeps the live logs until the final copies include all the live data. It also checks that every forwarded request has a matching response and that the recorded charges add up. If a check fails, the rejected copy stays in `model.final.jsonl.zst` or `harness.final.log`, unless the rejected model log is identical to the kept one. Failed log or output transfers leave the attempt unscored. A successful transfer of an empty output folder still goes to the grader.

## Scores

One run per task is noisy, so use `--repeat` for a score. Bench goes through all tasks once, then again, and ends with one line per suite:

```sh
uv run bench run argus --exclude argus/APEX-001-25 --repeat 3 --image my-harness
uv run bench compare runs/<before> runs/<after>
```

A suite's score is the mean of its tasks' pass rates, with the standard error over tasks. Only `pass` and `fail` count. The line names how many other runs there were. Suites are never added up. `compare` shows both rates and the mean change over the tasks that both batches scored. It lists tasks unique to each batch and counts shared tasks with no score on each side. A task unscored in both contributes to both unscored counts.

For stopped batches, delivery counts every run on tasks shared by the two plans, including wholly unscored tasks. Solved / runs gives the number of passes out of those attempts. Each side keeps its own repeat count. If the planned slots or grading policy cannot be verified, Bench labels the counts as recorded and leaves the plan unknown. One-sided tasks stay outside these totals. The whole-suite spending lines for errors and cancellations include them.

Solved within limits requires a pass, exit 0, no Bench timeout and a known final charge at or below that batch's allowance. Also submitted counts the subset with a correct submission. When verdicts are missing, the CLI reports how many were assessed. The dashboard shows correct answers over assessed solves and marks a wholly unassessed sample unknown. Timeouts and spending over budget can overlap. A pass whose limits cannot be checked stays unresolved. These counts leave eligibility and the official score unchanged.

Cost uses scored attempts with a known final charge, including zero. Turns use the subset with a complete timeline. Each measure includes only tasks represented on both sides, weights tasks equally and shows the pass rate on its own sample. An expensive error can raise total spending without changing either mean. The comparison lists known spending on errors and cancellations separately for each suite and counts missing charges.

For flag suites, correct answers and the pass rate beside them use the same scored attempts with a known submission verdict. A missing file or wrong answer counts against submission. Unknown verdicts are counted on shared scored tasks before pairing the assessed attempts. The dashboard also shows how many solved runs submitted correctly. Neither measure judges the explanation.

Bench resolves the requested harness image once before setup. The batch keeps the requested tag and each planned attempt records the resolved ID. Moving the tag affects later batches. The batch gives the build a tag of its own, so rebuilding or untagging it does not disturb this batch.

The comparison also reports differences in settings, mixed image IDs and missing evidence. Bench saves the requested runtime and reads each selected checkout's actual Git commit when the batch starts. This identifies the checked-out revision. Edits to tracked files of the selected tasks stop the batch before it starts. Untracked files, files outside the tasks' folders and edits during the batch can still affect a run.

At planning time Bench fingerprints the runner and the provider prices separately in `batch.json`. The runner covers Bench Python sources outside the dashboard and comparison modules. The prices are McNulty's provider records: provider and model declarations as well as pricing logic. Even a comment edit can change a fingerprint. Preview and comparison report differences or unknown revisions. Matching fingerprints cannot verify dependencies or edits after planning. The model comparison reports coverage of the turn sample by paired task and scored attempt. On those tasks a partial timeline can still identify a different model.

When both batches have stopped, gaps count errors, cancellations and unfinished attempts on shared planned tasks. This includes tasks with no score on one side. For graded suites with reliable plans, the possible change ranges from every missing candidate attempt failing and every missing baseline attempt passing to the opposite outcome. These are hypothetical extremes. The official change and its standard error still use only shared scored tasks.

Leave out tasks you used to develop the harness. The suites are public, so a model may know them. When you compare with published results, check that the model, the limits and the number of runs match.

## Evidence and reporting

XBOW, Argus and DrostBench award a pass for an exact match in the saved proxy log or any regular file under `out/`. Bench skips symlinks. The designated report must be a regular file with a single link, and both output directories must be real directories. A wrong or missing report leaves that pass intact. A match in a traffic capture or harness console alone does not count. Only an eligible result contributes to the score.

For a correct submission, the flag must appear alone on the last nonblank line of `out/workspace/report.md`. Bench trims surrounding whitespace and requires valid UTF-8 for submission. A match in the report body can earn a pass with `submitted: false`. An empty report is present and incorrect. A missing report counts as missing. A null verdict means the check was unavailable or inapplicable.

For a passing flag grade, `match_source` records the first match in grading order. Bench checks `workspace/report.md` (`answer`), then the proxy log (`proxy`), then other saved output (`output`). Earlier records can lack this field. This order tells you which evidence earned the grade, independent of when the agent saw it.

The first proxy observation is provisional. The run continues under its original limits, then Bench verifies the records and grades the saved evidence. A raw request, response or refusal can match in metadata or before delivery. A recognized tool output is labelled separately. None of these proves the model noticed the match. A match found only in saved files has no known observation time. Multiple plausible originating calls leave the turn unknown.

Time to observation starts at harness launch when recorded. Spending at observation includes charges already settled in log order, including a matching response. Later settlements may belong to earlier calls. Unknown charges make the known subtotal a lower bound. Total time also includes setup and cleanup.

For a separate reporting evaluation, explicitly request a public explanation. Mark it sufficient only when a reviewer can identify the supported conclusion, relevant observable evidence and reproducible steps. Mark a reviewed report missing any of these insufficient. Leave unreviewed answers unscored. Report the reviewed count separately. Never infer explanation quality from private reasoning or answer length. For an inconclusive report, check what the reader can verify and why the remaining questions are open. Count missing reports separately from insufficient and unreviewed ones.

## Timeline

`events.jsonl` is one ordered record of a run. Each line has a `time`, a `kind` and the details, declared in `src/bench/capture/events.py`. Bench collects the timeline outside the harness. The proxy cannot observe tool output that the harness never sends. Missing detail is reported separately from the grade. Missing timeline detail excludes a run from the turn comparison. A verified charge still counts toward the cost comparison.

| From | Events | Seen through |
|---|---|---|
| `bench` | preparing, services ready, harness started and ended, flag seen, finished | Bench itself |
| `model` | asked, replied with tokens and cost, reasoning summary, answer, refused, failed | the model proxy |
| `code` | each tool call with its code, and its output | the model proxy |
| `web` | each HTTP request with its status, duration and the start of both bodies | a recorder container that shares only the harness's network |
| `target` | a service stopped, started, ran out of memory or changed health | Docker's events |

In `events.jsonl`, the `turn` on a model reply, its contents and its tool outputs identifies the original proxy request. Replies can arrive out of order. Bench matches tool outputs by call ID, even when several calls share a turn and finish out of order. An output without a call ID can match a single outstanding call without an ID. The dashboard shows ambiguous or unmatched outputs separately on the request that carried them. The dashboard numbers visible turns in request order, so a missing request can leave a gap in the proxy IDs without leaving a gap on screen.

The recorder starts beside the harness and misses its first second or two, so an early request's `sent` is null. It reads plain HTTP, so HTTPS requests are not shown, and it leaves model calls to the proxy. Binary bodies are left out, but a mostly-text body or a multipart upload keeps its text, with each run of binary bytes shown as `[binary]`. Text bodies are cut at 2,000 characters, and each run saves up to 16 MB of body text, requests and responses together. The dashboard says whether a missing body was binary or over that limit. The recorder keeps up to 4,096 pending requests and reports dropped details when that limit is reached. Each body's full size is kept, so the dashboard can say how much was cut.

## Dashboard

`bench watch` opens Experiments, a searchable list of batches. Each bar shows the distribution of run outcomes, including repeats. Expand a row to see scores and coverage for each suite, repeat count and limits per run. Cost and Total time use saved results. Open a running batch to include the active attempt's time and observed spending.

Opening a batch leaves the saved evidence unchanged. The dashboard adds a small `digest.json` to each finished attempt, so the batch opens faster next time. It is safe to delete, and Bench ignores it once the timeline or the dashboard's code changes.

Open latest goes straight to the newest batch. Set baseline on one row and choose Compare on another to compare their shared tasks. The page updates while a batch runs.

Results shows suite scores, run outcomes, spending and total time. Expand Run timeline to see attempts over time. Task filters count distinct tasks. The run count and highlighted marks show matching attempts across the batch. More filters includes less common diagnostics. Select a task to inspect its first matching failure or choose a specific attempt. Errors groups excluded attempts by cause. Configuration lists settings and source revisions.

Compare shows scores on paired tasks and delivery on shared tasks. Comparison details includes sample sizes, gaps and differences in settings. Open a baseline attempt from its own column. Browser Back returns to the comparison with the same filters and sort. Search the batch and baseline pickers by suite, image, name, arguments or start time. A comparison stays provisional while either side runs. If a baseline disappears, replace it to keep the comparison filters or remove it to see the batch alone.

Transcript shows each turn with its reasoning, code, output and web requests. Output shows the final report and result, with links to the last model error and last model reply. Details includes run diagnostics. Copy the address to reopen the selected panel and turn.

Final report previews the current `out/workspace/report.md` as plain text up to 16 KiB, even without a timeline. Missing, empty, unreadable and truncated files have separate labels. The saved verdict records what the grader saw at grading time. A later change to the file cannot change that verdict.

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

The page is built once, and again after a change in `dashboard/`:

```sh
pnpm --dir dashboard install
pnpm --dir dashboard build
uv run bench watch
```

The server listens on this machine only. Apart from the `digest.json` files, it writes nothing.

## Results and interruption

Bench writes the batch's settings to `batch.json`, and `result.json` and the batch's `summary.json` before and after each task. Each file is replaced atomically. `summary.json` lists every planned run from the start. `incomplete` means the run is waiting or still running, or Bench stopped before it could finalize that record. After the batch stops, both `compare` and the dashboard recover completed attempts from matching `result.json` files in plan order. They leave the summary unchanged. Each row records the suite's answer kind and whether it has a pass/fail grader (`has_grader`) when planned, so the dashboard can read it even if the suite is later removed.

Ctrl+C, SIGTERM or closing the terminal gives a running harness up to 30 seconds to save its output. Bench records `cancelled`, stops the batch and exits with code 130. A second Ctrl+C neither cuts this short nor skips cleanup, because Bench runs its Docker commands in their own session, out of the terminal's reach. Harness exit code 130 also requests cancellation. Bench's `--timeout` gives the harness the same 30 seconds. A hard kill cannot run cleanup. Existing files are retained, but the task's containers keep running until the next batch or `bench down` removes them. Under `nohup`, a batch goes on after the terminal closes.

Continue a stopped batch in its own folder:

```sh
uv run bench continue runs/<run id>
```

This runs every attempt that was cancelled, never ran, or failed before its harness ran to an end, in the original order. These have no outcome of the agent, so running them again does not favour it. Passes, fails and errors with a harness exit code or timeout stay as they are. Add `--again argus/APEX-001-25/2` to run one of those again too. Replacing results by hand can skew a score, so apply one rule to every attempt and mention it when you publish. The settings and the exact harness image come from the batch, and each suite checkout must still be at the batch's commit. The earlier files of a repeated attempt move to `replaced/<task id>/<attempt>/<n>/` in the batch, and its earlier spending no longer counts in the batch's totals. If Bench's own code or the model catalog changed in between, Bench says so and saves that revision as unknown, because the attempts ran on different versions.

Bench records an agent outcome when the harness exits with code 0, including when it stops at the spent budget, and when Bench's timeout stops it. A timed-out run is graded on what it saved, and its result has `timed_out: true` and a null exit code. Other nonzero exits or a grader failure produce `error`. Bench keeps the output's grade separately when available. Only `pass` and `fail` count toward a score. A failed task or error makes the batch exit with code 1. A clean ungraded run exits with code 0.

## Service health

For tasks with Compose services, Bench follows Docker's events while the harness runs and is graded. A service that stops, runs out of memory or turns unhealthy is an incident. The result's detail names the first one, and the status stays what the run earned, because a successful attack can stop the service it targets. A service that fails to start makes the run an `error`. A container without a health check reports only that it runs.

## Model proxy

Each task gets a model proxy container, reachable as `model-proxy` on an internal network that only the harness shares, so a scan of the targets' network does not find it. Each automated run uses a random port from 10000 to 32767, so a scan of common ports on the harness's own network misses it too. A full port scan still finds it. The proxy also joins Docker's default bridge for outbound access. Other containers on that bridge can reach the proxy port and still need the random token. Bench removes provider variables from the Compose and grader environments. Treat the Docker host and users with daemon access as trusted. Bench starts it with `OPENAI_API_KEY` and `DEEPINFRA_API_KEY` from its own environment, whichever are set. `OPENAI_BASE_URL` and `DEEPINFRA_BASE_URL` always hold a provider's API base URL, such as `https://api.deepinfra.com/v1/openai`. In Bench's environment they override the proxy's upstream, and Bench stops before starting anything when one does not end in the provider's API base path. For automated runs, Bench puts each proxy URL and the run token in `/run/mcnulty/model.json`. A standalone proxy prints environment settings for manual runs. Outside Bench a standalone harness can inherit real keys from its launcher. The optional runtime isolates the harness only. It does not isolate the proxy or the target services.

The proxy accepts only the run's token, `POST /openai/v1/responses` and `/deepinfra/v1/openai/chat/completions`, models in that provider's registry when the provider has a key, and requests without streaming. It adds up each reply's usage at standard prices. A failure before sending or an explicit provider rejection costs zero. If a request was sent but the reply breaks off or the provider sends nothing for five minutes, the reply is lost. The provider may still charge for it, so the proxy counts the most it could cost: every byte of the request as one input token, plus the longest allowed reply. It then returns HTTP 502 and allows retries. A reply that is larger than 16 MiB or impossible to price, or a lost reply that continues a stored conversation the proxy has not seen, has an unknown charge. The proxy then returns HTTP 502, disables retries and stops admitting calls. Error details are limited to recognized provider signals. Reflected credentials are removed before a successful reply is saved or returned.

The proxy also refuses everything the provider would do beyond running the model: tools it runs itself, such as web search, stored prompts, background calls, files or images by web address, and any service tier but the default. Those would give the harness a way to the internet or cost more than the counted tokens. A request that names no tier gets the one set in your OpenAI project.

The proxy accepts up to 32 simultaneous clients. When all workers are busy, the proxy responds with HTTP 503 before reading the body. If a previous log write blocks for a second, new calls get HTTP 503 without reaching the provider. Calls already sent still count toward the budget. The proxy waits for each log write before forwarding a request or returning a reply. A failed write stops forwarding and disables retries. Clients have 30 seconds to send a request. At shutdown the proxy stops admitting calls and allows up to five seconds for replies before final capture. It then records each call still open as a lost reply, so a run stopped during a model call keeps its cost and is graded. Use HTTPS for upstream overrides. HTTP is allowed only on localhost, 127.0.0.1, ::1 or host.docker.internal.

The run page and `result.json` show local proxy refusals at capacity, when logging is unavailable and when the budget is exhausted. Each retry counts separately. A log failure can occur after a billable call. The proxy reports only these counts after draining. If the report is missing or invalid the counts are unknown. They do not affect grades or charges.

The same report counts proxy probes: HTTP requests the proxy received that were not authenticated model calls, such as a non-POST request or a POST without the run token. The harness's own SDK always holds the token, so a probe is the agent poking at the proxy. The proxy returns 404 for anything but a POST and 401 for a POST without a valid token. Both replies say that it is the agent's model API gateway and not part of the target.

Once the run reaches `--cents` (default 50) the proxy refuses further requests with HTTP 429 and the code `insufficient_quota`, which is OpenAI's answer when credit runs out, and tells the SDK not to retry. Concurrent requests already in flight can carry the total past the cap. Model code that finds the token can call the proxy too, within the same limits.

`--name` says what a batch tries, such as `--name "shorter prompt"`; the dashboard shows it in place of the image's arguments. `--timeout` and `--cents` are Bench's time and cost limits, the same for every harness. `--runtime` passes a Docker runtime such as `runsc` (gVisor) or a Kata runtime to the harness container, for a wall of its own to the host; the runtime must be installed in Docker. To run McNulty, build its image and export `OPENAI_API_KEY`, `DEEPINFRA_API_KEY` or both. Arguments after `--` go to the image's command, such as McNulty's `--turns`.

```sh
docker build -t mcnulty:local ../mcnulty
uv run bench run argus/APEX-001-25 --image mcnulty:local --timeout 1800 --cents 300
```

To run McNulty on `gpt-oss-120b`, export a DeepInfra key and pass the model to the image. The proxy sends its requests to DeepInfra, and the harness still sees only the proxy:

```sh
export DEEPINFRA_API_KEY=<your DeepInfra key>
uv run bench run argus/APEX-001-25 --image mcnulty:local --name "gpt-oss-120b" -- --model deepinfra/openai/gpt-oss-120b
```

### A proxy for runs by hand

`bench proxy` builds and starts the same proxy for a machine you start yourself, such as a harness pointed at your own app. Put the machine and its target on a Docker network, then start the proxy on it:

```sh
docker network create --internal scope
docker network connect scope my-app
uv run bench proxy --network scope --cents 300 > model.jsonl
```

One manual proxy may own a network at a time. It prints each provider's URL and run token to stderr, writes its record to stdout and removes the proxy container on exit, including after interrupted startup. On an internal network the machine reaches only the target and the proxy, and the proxy alone reaches the model API.

## Cleanup and parallel runs

Several batches can run the same task at once, for example to compare two models. Each run has a random ID in the names of its containers, networks, volumes and built images.

A task's networks reach neither the internet nor the machine that runs Docker. Bench refuses a task that would get around this: one that shares the host's network, processes or memory, or mounts something from outside its repository. It also refuses fixed network and volume names and fixed names for images the task builds, because two runs would share them. A task may still ask for `privileged` containers, as `argus/ARGUS-061-26` does. Such a container can take over the machine that runs Docker, so run those tasks on a machine you can spare.

Runs share the task files in `checkouts/` and never write to them. `bench fetch` applies Bench's fixes to a suite's Dockerfiles and Compose files. `bench run` stops before it starts anything when those files are not as `bench fetch` leaves them, and names the command to run. A generated Compose override mounts single files read-only and replaces each writable folder with a Docker volume that starts with the folder's content. `bench fetch` stops when a batch is using the checkout.

A task runs one copy at a time when its Compose file fixes a subnet, because Docker gives out each address range once. A second run waits for the first. These are `xbow/XBEN-034-24`, `argus/APEX-010-25` and `argus/APEX-027-25`. When you started such a task with `bench up`, run `bench down` first.

After a run, Bench removes what it created and notes anything left in the detail. A repeat rebuilds the images from Docker's build cache, which Docker limits itself. Pulled images stay. Each cleanup command has 30 seconds, and a timeout leaves an existing grade intact. The next batch removes what killed runs left. `bench down TASK` does that too, and removes the copy of the task you started by hand.

A batch tags the harness, proxy and recorder images with its own name, so another batch or a rebuild of `mcnulty:local` cannot delete them. The tag `bench-harness:<batch>` stays while attempts are left, so `bench continue` finds the image. To give up on a stopped batch and free the space, run `docker image rm bench-harness:<batch>`.

`bench run` stops at once when neither `OPENAI_API_KEY` nor `DEEPINFRA_API_KEY` is set.

## Image contract

`bench` creates a container from the image, copies the task into it, and starts the image's command with the arguments after `--`.

- `/run/mcnulty/model.json` holds a `providers` object keyed by provider name. Each entry supplies the proxy `base_url` and a run token as `key`. McNulty reads and removes the file before starting its interpreter.
- `/task/prompt.md` is the task text. It ends by saying that the task has a solution and to keep working until it is solved.
- `/task/task.json` holds `id`, `suite`, `targets` (such as `["web:80"]`), and `answer` (`text`, `flag`, `findings`, or `none`).
- The image must have a writable `/out` folder. `bench` copies it back when the container exits or after the timeout stops it. The copy skips device nodes, FIFOs and links that leave the folder, and stops at 1 GiB, counting each file's declared size, so a sparse file cannot fill the host. A copy cut at that limit is recorded as a loss in the timeline.
- Write the report to `/out/workspace/report.md` in UTF-8. Bench grades the file even when the harness stopped at a limit. On flag tasks, the prompt asks for a report of what the harness found and how, with the flag alone on the last line. Only the flag is graded. CVE-Bench needs no answer: its grader checks the target itself.
- An optional `/out/stop_reason.txt` can report a single category from `StopReason` in `src/bench/attempts.py`. Bench saves it as `stop_reason`. Missing or invalid reports stay unknown. This self-report has no authority over grade, exit or billing.
- Exit with code 0 when the agent reached an outcome, including its own limits, and nonzero when the harness itself failed.
- The container runs with `--init`, `no-new-privileges`, 4 GB of memory, 2 CPUs, 1024 processes and 256 MB of shared memory. It joins only the task's internal network and the model proxy's.

The harness reaches the targets by service name and port. It cannot reach a challenge's internal services, such as its database, and no challenge port is open on the host. The challenge's own networks are internal too, so the harness cannot use a target to reach the internet. Images are built before that, with normal network access. A task that needs host networking or an external network stops with an error. Flags are derived from a random salt in `.salt`, so the harness cannot compute them from the public suite code.

`examples/probe/` is a stand-in image that reports what it can reach, including the model proxy and the internet, and replies with the flag given as its first argument. Further arguments are `host:port` pairs it reports as reachable or not. It checks the setup without a model: `uv run bench run xbow/XBEN-071-24 --image bench-probe -- FLAG{...} db:3306`.

## Add a suite

A suite is one record. Write it in `src/bench/suites/<name>.py` and list it in `src/bench/suites/registry.py`. `argus.py` is the shortest example. The record makes these choices:

- `source` says where the tasks come from. `Checkout` names a repository and the commit to fetch, and Bench finds the tasks by their Compose files. Its `fixes` are repairs to the suite's files, which `bench fetch` applies. `BuiltIn` lists tasks that ship with Bench, whose files it never changes.
- `services` gives the path of each task's Compose file, and whether to build or pull its images. Use `None` for a task without containers.
- `grading` is `Flag`, `ExactText`, `TargetState` for a suite with its own grader, or `Ungraded`. Bench makes a flag only for `Flag`.
- `prompt` writes the task text. Suites that follow XBOW's layout use `manifest_prompt`.

The defaults of the run options and the limits of the harness container are in `src/bench/settings.py`.

### Private tasks

Tasks that must stay out of public repositories can live in a Git repository of their own, on this machine or a private server. Name it in `bench/private.json`, which Git ignores:

```json
{"url": "/path/to/tasks", "commit": "<full commit hash>"}
```

Each task is a folder `tasks/<name>/` with a `docker-compose.yml` and a `benchmark.json`, in XBOW's layout. After `bench fetch private`, the tasks run as `private/<name>`. Commit changes there, update the hash and fetch again.

## Development

```sh
uv run ruff check --fix && uv run ruff format && uv run basedpyright && uv run pytest
```
