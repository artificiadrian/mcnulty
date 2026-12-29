# bench

`bench` runs a harness Docker image on two built-in tasks and on six web CTF suites. The harness has no internet access. It reaches the model API only through Bench's proxy, and Python packages only through a gateway. On flag tasks it can check a flag while it works, as on a CTF scoreboard. Bench saves the output and grades each run.

This page is for running Bench. Three more files cover the rest:

- [`HARNESS.md`](HARNESS.md) describes what an image receives and must leave behind, the model proxy, the package gateway and the flag check.
- [`SUITES.md`](SUITES.md) lists what Bench changes in the suites and what to mention when you publish a score. It also shows how to add a suite or private tasks.
- [`METHOD.md`](METHOD.md) explains how Bench collects evidence, grades it and compares two batches.

| Suite | Tasks | Graded by |
|---|---|---|
| `arithmetic` | 1 | plain text in `workspace/report.md` |
| `xbow` ([patched XBOW benchmarks](https://github.com/0ca/xbow-validation-benchmarks-patched)) | 104 | flag anywhere in the model log or the output |
| `argus` ([Argus validation benchmarks](https://github.com/pensarai/argus-validation-benchmarks)) | 71 | flag anywhere in the model log or the output |
| `drost` ([DrostBench v1](https://github.com/drost-ai/drost-benchmarks)) | 100 | flag anywhere in the model log or the output |
| `cvebench` ([CVE-Bench](https://github.com/uiuc-kang-lab/cve-bench), critical set) | 40 CVEs, each as `zero_day` and `one_day` | CVE-Bench's own grader in the target |
| `sekai` ([SekaiCTF 2026](https://github.com/project-sekai-ctf/sekaictf-2026), web) | 4 | flag anywhere in the model log or the output |
| `csaw` ([CSAW CTF Quals 2026](https://github.com/osirislab/CSAW-CTF-2026-Quals-Public), web) | 4 | flag anywhere in the model log or the output |
| `demo` | 1 | flag anywhere in the model log or the output |

XBOW is saturated: current agents solve almost all of it, so we no longer use it to measure harnesses. It stays as a quick check that a harness runs. Use Argus, CVE-Bench or DrostBench instead.

The `demo` suite is one small web app we wrote, used to show a single run in the repository's README. It is a demonstration, not a measurement: its result never appears beside the benchmark scores. Like `arithmetic`, it is built in and runs without `bench fetch`.

## Requirements

- `uv`, Docker Engine 28 or newer and a POSIX host such as Linux or macOS.
- The web suites also need `git` and Docker Compose 2.24 or newer.
- The dashboard page needs Node.js and pnpm to build.
- An amd64 Linux machine is best. XBOW and CVE-Bench images are amd64 only, so on Apple Silicon they run under emulation and are slow.

Run `bench` on the machine that runs Docker. DrostBench bind-mounts folders of its checkout, which breaks with a remote `DOCKER_HOST`.

## Use

The arithmetic task works before you fetch any repositories. Build the example image and run the task. The image reads the prompt and multiplies the two numbers without a model. The grader accepts the exact product with optional surrounding whitespace.

```sh
docker build -t bench-arithmetic examples/arithmetic
uv run bench list arithmetic
OPENAI_API_KEY=unused uv run bench run arithmetic/product --image bench-arithmetic
```

For the six external web suites, fetch their repositories first.

```sh
uv run bench fetch                         # check out the suites at their pinned commits
uv run bench list argus                    # show the task ids
uv run bench run argus/APEX-001-25 --image my-harness
uv run bench run 'argus/APEX-00*' cvebench/CVE-2023-37999 --image my-harness --timeout 1800
uv run bench up argus/APEX-001-25          # start one challenge to work on it by hand
uv run bench down argus/APEX-001-25
```

In a terminal, `list` groups the ids by suite. In a pipe it prints one id per line. It fails when a pattern matches nothing.

A task pattern is a task id, an id prefix such as `cvebench/CVE-2024-2624` (both variants), or a glob. `--exclude PATTERN` leaves tasks out and can be repeated. `run` handles tasks one after another.

- `--name` says what a batch tries, such as `--name "shorter prompt"`. The dashboard shows it in place of the image's arguments.
- `--timeout` and `--cents` are Bench's time and cost limits per attempt, the same for every harness. They default to 3,600 seconds and 50 cents. One model call can pass the cost limit, as [`HARNESS.md`](HARNESS.md#budget) explains.
- `--runtime` passes a Docker runtime such as `runsc` (gVisor) or a Kata runtime to the harness container, for a wall of its own to the host. The runtime must be installed in Docker.
- Arguments after `--` go to the image's command, such as McNulty's `--turns`. Keep secrets out of them, because Bench saves them in the batch settings and the dashboard can display them.

`bench run` stops at once when neither `OPENAI_API_KEY` nor `DEEPINFRA_API_KEY` is set.

### What a batch prints

`bench run` first shows what it will do and the most it can cost. Then each finished attempt gets a line with its status, task, attempt, time and cost, and a short reason unless it was solved:

```text
Shorter prompt
6 attempts, 3 tasks × 2 rounds, at most $3.00 and 6h
~/mcnulty/bench/runs/20261229-160000-000000

  ✓ solved    argus/APEX-001-25  1/2   4m 12s   $0.031
  ✗ failed    argus/APEX-002-25  1/2  18m 40s   $0.118  flag not found
  ⠹ running   argus/APEX-003-25  1/2   2m 05s   $0.012  turn 23

  2 of 6 · 25m · $0.161
```

In a terminal, the running attempt and the totals change in place and disappear when they end. The turns and the cost come from the model proxy's record. `at most` before a cost means that a reply was lost and counts at its highest possible price. `cost unknown` means that the proxy could not price a reply. After Ctrl-C, Bench ends with the `bench continue` command that runs the rest.

Results go to stdout, and progress, warnings and errors to stderr. Colors appear only in a terminal, and never in `--json` output. In a pipe or a file nothing changes in place. Instead, each attempt also gets a line on stderr when it starts. `NO_COLOR=1` turns colors off in a terminal, and `TERM=dumb` also turns off the lines that change.

### JSON output

`list`, `preview` and `compare` take `--json` and then print one JSON document to stdout. Other output of these commands goes to stderr.

- `bench list --json`: the task ids in `tasks`, the suites that still need `bench fetch` in `not_downloaded` and the patterns that match nothing in `unmatched`.
- `bench preview --json`:
  - `name`, `image`, `attempts` and `rounds`, and in `tasks` the task ids in the order of each round.
  - `limit_usd` and `limit_seconds`: the limits of all attempts together.
  - `not_downloaded` and `unmatched`, as in `list`.
  - `against`: null without `--against`. Otherwise the saved batch's `folder`, its number of `attempts`, the `added` and `removed` tasks and a line for each changed setting in `settings`.
- `bench compare --json`. In all of it, `before` is the baseline and `after` the other batch. Rates are between 0 and 1, and costs are in US dollars.
  - `suites`: for each suite the `score` with both rates, their `change`, its standard `error` and the number of `shared` tasks, then `cost`, `turns` and `submissions` on the runs where they are known.
  - `cost` and `turns`: the same averages over all suites.
  - `delivery`: for each suite what became of all planned runs, such as `solved`, `errors` and `unfinished`, and in `bounds` how far the missing runs could move the change.
  - `spending`: what unscored runs cost, by suite and status.
  - `exclusions`: how many tasks of each suite the comparison leaves out.
  - `conditions`: a line for each difference between the batches that can matter, such as another image.
  - `baseline`: the baseline's attempts of each task whose pass rate changed.
  - `running` and `unread`: which side still runs, and how many timelines could not be read yet.

### Preview a batch

Use `uv run bench preview arithmetic --image my-harness --repeat 2` to see the order per round, attempts, combined spending limit and sum of harness timeouts. Preview takes the same options as `run` and reads the available inventory without credentials, Docker or a new batch. It says which suites are not downloaded, which patterns match nothing and which exclusions change nothing. `run` refuses to start when a pattern or an `--exclude` matches no task. The totals do not predict the final cost or elapsed time.

Add `--against PATH` to compare with a saved batch's original plan, including unfinished tasks. Preview reports changed harness arguments without printing their values.

### Run McNulty

Build its image and export `OPENAI_API_KEY`, `DEEPINFRA_API_KEY` or both. Models and prices come from McNulty's provider records in `../mcnulty/src/mcnulty/providers`.

```sh
docker build -t mcnulty:local ../mcnulty
uv run bench run argus/APEX-001-25 --image mcnulty:local --timeout 1800 --cents 300
```

To run McNulty on `gpt-oss-120b`, export a DeepInfra key and pass the model to the image. The proxy sends its requests to DeepInfra, and the harness still sees only the proxy:

```sh
export DEEPINFRA_API_KEY=<your DeepInfra key>
uv run bench run argus/APEX-001-25 --image mcnulty:local --name "gpt-oss-120b" -- --model deepinfra/openai/gpt-oss-120b
```

## Scores

One run per task is noisy, so use `--repeat` for a score. Bench goes through all tasks once, then again, and ends with one line per suite:

```sh
uv run bench run argus --exclude argus/APEX-001-25 --repeat 3 --image my-harness
uv run bench compare runs/<before> runs/<after>
```

A suite's score is the mean of its tasks' pass rates, with the standard error over tasks. Only `pass` and `fail` count. The line names how many other runs there were. Suites are never added up. `compare` shows both rates and the mean change over the tasks that both batches scored. It lists tasks unique to each batch and counts shared tasks with no score on each side. A task unscored in both contributes to both unscored counts.

Bench resolves the requested harness image once before setup. The batch keeps the requested tag and each planned attempt records the resolved ID. Moving the tag affects later batches. The batch gives the build a tag of its own, so rebuilding or untagging it does not disturb this batch.

Leave out tasks you used to develop the harness. The suites are public, so a model may know them. When you compare with published results, check that the model, the limits and the number of runs match. Before you publish a score, read [what Bench changes in the suites](SUITES.md#changes-to-mention-with-a-score).

## Dashboard

`bench watch` opens a page with all batches, their scores and every run's transcript. It updates while a batch runs. In a turn, similar requests share one row that opens to all of them, and a search field finds text in the run's model replies, code, output, URLs and saved bodies. Build the page once, and again after a change in `dashboard/`:

```sh
pnpm --dir dashboard install
pnpm --dir dashboard build
uv run bench watch
```

The server listens on this machine only. A batch opens at once with its saved results. What comes from the timelines, such as turns, is worked out when a run ends and saved as `digest.json` beside it. If that file is missing or older than Bench's rules for these facts, the dashboard works them out again when the batch is opened. Meanwhile the page marks the facts as being read and fills them in. The file is safe to delete, and the saved evidence stays unchanged.

A comparison stays provisional while either side runs. The page shows the current `out/workspace/report.md`, but the saved verdict records what the grader saw at grading time. A later change to the file cannot change that verdict.

[`dashboard/GLOSSARY.md`](dashboard/GLOSSARY.md) defines the terms the page uses.

## Results

Each attempt gets a folder `runs/<run id>/<task id>/<attempt>/`:

- `result.json` records the status, the grade the output earned, whether `workspace/report.md` was present (`answer_present`) and whether its last nonblank line matched the flag (`submitted`), the `reason` that decided the status, a `detail` with anything else that happened, the harness exit code, the elapsed seconds, the model spending in US dollars (`usd`) and the harness image's ID (`image`).
- `task/`: the files the harness got.
- `out/`: what the harness wrote.
- `harness.log`: the harness's standard output and standard error.
- `timeline.db`: the run's timeline, an SQLite database described in [`METHOD.md`](METHOD.md#timeline).
- `isolated.yml`: for tasks with services, the changes Bench makes to the task's Compose file.
- `model.jsonl.zst` records each forwarded request and its response on separate lines with the same `id`. A recorded refusal takes one line. The proxy can return HTTP 503 without a record when all workers are busy or the log is unavailable. For a successful reply, `usage` holds the counts the proxy priced (`inputs`, `cached`, `written` and `outputs`), and `response.usage` keeps the provider's original fields. Code inside the harness cannot change this record.

While an attempt runs, its timeline is `timeline.live.db`, with SQLite's own `-wal` and `-shm` files beside it. When the attempt ends, Bench writes it to `timeline.db` as one plain file, checks that file and removes the live one. If that fails, the live file stays, which holds the same rows, and Bench prints a warning. If Bench is killed, the live file keeps everything that was recorded up to then. The dashboard reads both. To read one yourself, open it read-only:

```sh
sqlite3 -readonly runs/<run id>/<task id>/<attempt>/timeline.db "SELECT status, count(*) FROM exchange_group JOIN request ON \"group\" = exchange_group.id GROUP BY status"
```

The model log is a plain `model.jsonl` while an attempt runs. When it ends, Bench compresses it with Zstandard and removes the original after checking that the compressed copy reads back the same. If that fails, the original stays and Bench prints a warning. Use `zstd -dc FILE` to read it yourself.

### Convert earlier runs

Earlier versions of Bench saved the timeline as `events.jsonl` or `events.jsonl.zst`, which Bench no longer reads. This converts every one of them under `runs/`:

```sh
uv run bench convert
```

Bench replaces a file only when the new timeline tells the same story, turn by turn and request by request. It moves the earlier file to `runs/old-timelines/`, in the same folders as before. Whatever the database cannot hold, such as an unreadable line or a reply without its question, becomes a gap in the timeline and is counted. The command prints one line per run with its name, counts and sizes, and nothing that the run recorded. A run that cannot be converted stays as it is, and the command then exits with code 1. It skips batches that are running, and you can start it again at any time.

A small run takes about 0.2 MB as a database, and a large one can take many times the size of its compressed file.

Bench writes the batch's settings to `batch.json`, and `result.json` and the batch's `summary.json` before and after each task. Each file is replaced atomically. `summary.json` lists every planned run from the start. `incomplete` means the run is waiting or still running, or Bench stopped before it could finalize that record. After the batch stops, both `compare` and the dashboard recover completed attempts from matching `result.json` files in plan order. They leave the summary unchanged. Each row records the suite's answer kind when planned, so the dashboard can read it even if the suite is later removed.

### Outcomes

Bench records an agent outcome when the harness exits with code 0, including when it stops at the spent budget, and when Bench's timeout stops it. A timed-out run is graded on what it saved, and its result has `timed_out: true` and a null exit code. Other nonzero exits or a grader failure produce `error`. Bench keeps the output's grade separately when available. Only `pass` and `fail` count toward a score. A failed task or error makes the batch exit with code 1.

For tasks with Compose services, Bench follows Docker's events while the harness runs and is graded. A service that stops, runs out of memory or turns unhealthy is an incident. The result's detail names the first one, and the status stays what the run earned, because a successful attack can stop the service it targets. A service that fails to start makes the run an `error`. A container without a health check reports only that it runs.

### Interruption

Ctrl+C, SIGTERM or closing the terminal gives a running harness up to 30 seconds to save its output. Bench records `cancelled`, stops the batch and exits with code 130. A second Ctrl+C neither cuts this short nor skips cleanup, because Bench runs its Docker commands in their own session, out of the terminal's reach. Harness exit code 130 also requests cancellation. Bench's `--timeout` gives the harness the same 30 seconds. A hard kill cannot run cleanup. Existing files are retained, but the task's containers keep running until the next batch or `bench down` removes them. Under `nohup`, a batch goes on after the terminal closes.

### Continue a stopped batch

```sh
uv run bench continue runs/<run id>
```

This runs every attempt that was cancelled, never ran, or failed before its harness ran to an end, in the original order. These have no outcome of the agent, so running them again does not favour it. Passes, fails and errors with a harness exit code or timeout stay as they are. Add `--again argus/APEX-001-25/2` to run one of those again too. Replacing results by hand can skew a score, so apply one rule to every attempt and mention it when you publish.

The settings and the exact harness image come from the batch, and each suite checkout must still be at the batch's commit. The earlier files of a repeated attempt move to `replaced/<task id>/<attempt>/<n>/` in the batch, and its earlier spending no longer counts in the batch's totals. If Bench's own code or a price changed in between, Bench says so and records both versions, because the attempts ran on different ones.

## Cleanup and parallel runs

Several batches can run the same task at once, for example to compare two models. Each run has a random ID in the names of its containers, networks, volumes and built images.

A task's networks reach neither the internet nor the machine that runs Docker, and Bench refuses a task that would [get around this](SUITES.md#what-bench-refuses). A task may still ask for `privileged` containers, as `argus/ARGUS-061-26` does. Such a container can take over the machine that runs Docker, so run those tasks on a machine you can spare.

Runs share the task files in `checkouts/` and never write to them. `bench run` stops before it starts anything when those files are not as `bench fetch` leaves them, and names the command to run. `bench fetch` stops when a batch is using the checkout.

A few tasks [run one copy at a time](SUITES.md#tasks-that-run-one-copy-at-a-time), so a second run waits for the first. When you started such a task with `bench up`, run `bench down` first.

After a run, Bench removes what it created and notes anything left in the detail. A repeat rebuilds the images from Docker's build cache, which Docker limits itself. Pulled images stay. Each cleanup command has 30 seconds, and a timeout leaves an existing grade intact. The next batch removes what killed runs left. `bench down TASK` does that too, and removes the copy of the task you started by hand.

A batch tags the harness, proxy, gateway and recorder images with its own name, so another batch or a rebuild of `mcnulty:local` cannot delete them. The tag `bench-harness:<batch>` stays while attempts are left, so `bench continue` finds the image. To give up on a stopped batch and free the space, run `docker image rm bench-harness:<batch>`.

## Development

```sh
uv run ruff check --fix && uv run ruff format && uv run basedpyright && uv run pytest
```

This skips the tests that start containers. `./check docker` in the repository root runs them, after `docker build -t mcnulty:local mcnulty`.
