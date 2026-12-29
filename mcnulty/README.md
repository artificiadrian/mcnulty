# McNulty

McNulty is a security agent that ships as a Docker image. You give it one task, such as "test this web app for broken access control", and it works on its own until it has an answer. It has one tool, `run`, which executes Python in an interpreter that persists for the task, with builtin helpers for shell commands and background jobs.

The [root README](../README.md) explains how it works and shows how to build the image and start a first run. It also has the results and their caveats.

## Run it

The model keeps its report in `workspace/report.md` in the mounted folder, and a completed run also prints it to stdout. If the model wrote no file, its final reply becomes the report. A run stopped at a limit keeps the latest draft. `trace.jsonl` records every turn and call, each output as the model saw it and the model's reasoning. `workspace/calls/` holds each call's code and up to 1 GiB of its output, and `stop_reason.txt` records why the run ended. Treat the trace as private. Ctrl-C stops the run and exits 130.

While it works, McNulty writes one line per turn to stderr, with the time and cost so far and what the turn did. It never shows the task, the model's code or its output there:

```text
openai/gpt-6-luna, high effort, at most 200 turns, 30 minutes, $5.00
  turn 1    0:04   $0.0002   run
  turn 2    0:09   $0.0005   run, exit 1
  turn 3    0:31   $0.0011   done

Report  /out/workspace/report.md
Trace   /out/trace.jsonl
```

In a terminal the lines have colors, which needs `-it` in the `docker run` command. `-e NO_COLOR=1` turns them off. Leave `-it` out in scripts and when you redirect the report to a file, because Docker then puts both streams into one.

A run that ends without an answer says why, such as `Stopped: turn limit`. Use an empty output folder for each run, because McNulty never overwrites an earlier report or trace.

Options: `--model` (`openai/gpt-6-luna` by default, `deepinfra/openai/gpt-oss-120b` or `deepinfra/Qwen/Qwen4-35B-A3B`), `--effort`, `--turns` (default 200), `--minutes`, `--usd`, `--compact-at` and `--out` (default `/out`). The task is the first argument, `-` for stdin, or the file `--prompt` names.

Long runs get expensive because the model rereads its whole conversation each turn. After 100,000 tokens (60,000 for gpt-oss-120b), McNulty asks it for notes and for the calls worth keeping, through a second tool, `compact`, that it offers only then. The conversation then starts over with the task, those notes, the chosen calls with the functions they use, and the last five calls. Every other call shrinks to one line or stays only in its file. The interpreter and all files stay as they were.

A call can kill the interpreter, for example by using too much memory, or block it for good. McNulty then stops everything that the interpreter had started and gives the model a fresh one in the same workspace. The model reads why the interpreter was lost, as far as Linux tells, and that its variables, sessions and jobs are gone while the files remain. The trace records the cause in the call's `loss`. The run ends with `interpreter_lost` after three such calls in a row, or when no new interpreter can start.

To look things up, the model can import `history`, a short module that McNulty then adds to the workspace. It opens earlier calls and searches their code, full output, reasoning and notes. `--compact-at` sets another number of tokens, and a very high one turns this off.

Model code can read the key you pass. For anything beyond a quick local test, keep the key in a proxy and the run on an internal network that holds only the target. Run these from `mcnulty/`, with `OPENAI_API_KEY` or `DEEPINFRA_API_KEY` exported for the proxy:

```sh
docker network create --internal \
  --opt com.docker.network.bridge.gateway_mode_ipv4=isolated \
  --opt com.docker.network.bridge.gateway_mode_ipv6=isolated scope
docker network connect scope my-app
uv run --project ../bench bench proxy --network scope --cents 300 > model.jsonl
```

Without the two options, the container can still reach services on your machine. They need Docker Engine 28 or newer.

`bench proxy` prints a token and the base URL, and writes a record of each model call to `model.jsonl`. In another terminal:

```sh
docker run --rm -it --shm-size 256m --network scope \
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
