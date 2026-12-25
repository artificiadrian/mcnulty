# McNulty

McNulty is a security agent that ships as a Docker image. You give it one task, such as "test this web app for broken access control", and it works on its own until it has an answer. It has one tool, `run`, which executes Python in an interpreter that persists for the task, with builtin helpers for shell commands and background jobs.

The [root README](../README.md) covers the philosophy, results and caveats.

## Run it

Build the image from this directory. Live runs cost money.

```sh
docker build -t mcnulty:local .
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

The model keeps its report in `workspace/report.md` in the mounted folder, and a completed run also prints it to stdout. If the model wrote no file, its final reply becomes the report. A run stopped at a limit keeps the latest draft. `trace.jsonl` records every turn, call, output and the model's reasoning, and `stop_reason.txt` records why the run ended. Treat the trace as private. Ctrl-C stops the run and exits 130.

Options: `--model` (`openai/gpt-6-luna` by default, `deepinfra/openai/gpt-oss-120b` or `deepinfra/Qwen/Qwen4-35B-A3B`), `--effort`, `--turns` (default 200), `--minutes`, `--usd` and `--out` (default `/out`). The task is the first argument, `-` for stdin, or the file `--prompt` names.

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
