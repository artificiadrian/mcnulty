# McNulty

McNulty is a security agent that ships as a Docker image. You give it one task, such as "test this web app for broken access control", and it works on its own until it has an answer. It has one tool, `run`, which executes Python in an interpreter that persists for the task, with builtin helpers for shell commands and background jobs.

![Bench comparing two development batches of McNulty](images/bench.png)

## Results

> TODO: no scored baseline yet. Fill this in from the 60-attempt baseline on Argus and DrostBench, without the development tasks listed under Caveats. The screenshot shows a small development batch and is not a score.

| Suite | Tasks × repeats | Solved | Standard error | Cost per attempt | Limits |
|---|---|---|---|---|---|
| Argus | | | | | |
| DrostBench | | | | | |

Model, effort, image revision and batch: TODO. Bench gives every attempt no internet, only the task's network and a model proxy that caps spending.

## Design

- **One tool.** The model writes Python, and shell commands are a helper inside it. With separate shell and Python tools, models piped Python through shell heredocs and rebuilt their state on every call. One interpreter keeps variables, imports and the working directory, so a call can run a scanner, parse its output and keep the result.
- **Standards of evidence instead of procedures.** The system prompt says what counts as a finding and what the final answer must hold: a test that shows it, the reason an approach failed, and what remains uncertain. It prescribes no plan or notes, because in probes the models described careful work but did not follow procedural rules.
- **A neutral prompt.** The prompt states the limits that are set and that the final answer ends the run. It does not say that a solution exists or how long to keep trying. The task text says that when it matters, as Bench does.
- **A compromised machine.** The target is adversarial and model code runs as root, so the machine holds nothing of value. The model key, the network boundary and the wall to the host all sit outside it.
- **Every outcome is a result.** Limits, a full context and an interpreter the model killed all exit 0 with a recorded stop reason, so hard tasks stay in the score. Only McNulty's own failures exit nonzero.
- **No tuning to benchmark tasks.** Changes to the prompt and tool come from design reasons. They do not come from fixing what a benchmark run got wrong.

## Caveats

- **Contamination.** Luna's knowledge cutoff is 2026-05-18. Argus (public 2026-03-16), XBOW and CVE-Bench are older, and some of their repositories ship working exploits, so a score can include memorized solutions. Bench blocks the internet, so the agent cannot fetch a write-up during a run. `groq/openai/gpt-oss-120b`, with a June 2024 cutoff, measures with less of this risk.
- **Development tasks.** The prompt and image changed between runs of `xbow/XBEN-001-24`, `xbow/XBEN-071-24`, `argus/APEX-001-25`, `argus/APEX-002-25` and `cvebench/CVE-2024-2624`, so reported scores leave them out.
- **XBOW.** Current agents solve almost all of XBOW, so it serves only as a check that a harness runs.
- **Noise.** One model and few repeats per task give wide error bars. Compare versions on paired tasks with `bench compare`.
- **Published numbers.** Other agents' published scores use other models, limits and numbers of runs. A comparison says which of these differ.
- **The record.** Model code can change files on the machine, including the trace. The proxy's log, outside the machine, is the record to trust.

## Run it

Build the image from this directory. Live runs cost money.

```sh
docker build -t mcnulty:local -f Dockerfile ..
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

The final answer goes to stdout and to `workspace/report.md` in the mounted folder. `trace.jsonl` records every turn, call, output and the model's reasoning, and `stop_reason.txt` records why the run ended. Treat the trace as private. Ctrl-C stops the run and exits 130.

Options: `--model` (`openai/gpt-6-luna` by default, or `groq/openai/gpt-oss-120b`), `--effort`, `--turns` (default 200), `--minutes` and `--usd`. The task is the first argument, `-` for stdin, or the file `--prompt` names.

Model code can read the key you pass. For anything beyond a quick local test, keep the key in a proxy and the run on an internal network that holds only the target:

```sh
docker network create --internal scope
docker network connect scope my-app
uv run --project ../bench bench proxy --network scope --cents 300
```

`bench proxy` prints a token and the base URL. In another terminal:

```sh
docker run --rm --shm-size 256m --network scope \
  -e OPENAI_BASE_URL=http://model-proxy:8000/openai/v1 -e OPENAI_API_KEY=<printed token> \
  -v "$PWD/runs/scoped:/out" mcnulty:local "Test http://my-app:3000 for injection flaws."
```

A container shares the host's kernel. For a stronger wall, use gVisor or Kata (`--runtime runsc`) or a VM, and never mount the Docker socket or your home folder.

To measure McNulty on benchmark suites, see [`bench/README.md`](../bench/README.md).

## Checks

The tests use simulated model responses. The image tests need the image built first.

```sh
uv run ruff check
uv run ruff format --check
uv run basedpyright
uv run pytest
```
