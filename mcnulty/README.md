# McNulty

McNulty is an agent that lives on a machine and works on one task there on its own. The controller calls the model's provider and records the run. It has one tool on the same machine, with the controller's user and rights: `run` executes code in a persistent Python interpreter. Helpers in that interpreter run shell commands and background processes, so one call can run a scanner, parse its output and keep the result. In the image that user is root, so model code can install packages and use every tool on the machine.

Treat the machine as compromised from the start: the target is adversarial and model code can do anything the machine allows. So keep nothing of value on it, and put every protection outside it. The sections below show how.

## Run it

Build the image from this directory. Live calls cost money.

```sh
docker build -t mcnulty:local -f Dockerfile ..
```

Run one task against an app on your machine. The task is the first argument, or `-` to read it from stdin. Results land in the mounted folder:

```sh
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

Each turn prints one progress line to stderr, and the final answer goes to stdout. Ctrl-C stops the run and records it as `cancelled`. On Linux, an app that listens only on 127.0.0.1 is not reachable this way; let it listen on all interfaces or add `--network host`.

McNulty also runs outside the image, on any Linux machine with Python 3.15: `uv tool install /path/to/mcnulty`, then `mcnulty "task" --out runs/first`. Model code then runs as your user on that machine, so use a machine you can give away, such as a VM.

Bench runs the same image against benchmark tasks, with no internet, a model proxy and its own time and cost limits:

```sh
cd ../bench
uv run bench run argus/APEX-001-25 --image mcnulty:local --timeout 1800 --cents 300
```

## Keep the machine worthless

The machine holds what the model needs and nothing else. Three things outside it do the protecting.

- **The key.** Give the machine a token for a model proxy, not your OpenAI key. The proxy holds the key, caps spending and records every request and response in a log that model code cannot change. Bench always does this. For a local run, start the same proxy with `bench proxy`, shown below. Without a proxy, use an OpenAI project key with a low spending limit, since model code can read it.
- **The network.** A security agent can attack anything it can reach. By default a container reaches your network and the internet. To keep a run to its target, put the machine on an internal Docker network that holds only the target and the proxy:

  ```sh
  docker network create --internal scope
  docker network connect scope my-app
  uv run --project ../bench bench proxy --network scope --cents 300
  ```

  `bench proxy` prints the settings the machine needs and streams the proxy's record to stdout until Ctrl-C. In another terminal:

  ```sh
  docker run --rm --shm-size 256m --network scope \
    -e OPENAI_BASE_URL=http://model-proxy:8000/openai/v1 -e OPENAI_API_KEY=<printed token> \
    -v "$PWD/runs/scoped:/out" mcnulty:local "Test http://my-app:3000 for injection flaws."
  ```

- **The wall to the host.** A container shares the host's Linux kernel. For a stronger wall, run the image under gVisor or Kata (`docker run --runtime runsc`, or `bench run --runtime runsc`), or inside a VM. Docker Desktop on macOS already runs containers in a VM. Never mount the Docker socket or your home folder into the machine.

## Options and output

The command takes the task, `--prompt` (the task file when no task is given, default `/task/prompt.md`), `--out` (default `/out`), `--model` (`openai/gpt-6-luna`, the default, or `groq/openai/gpt-oss-120b`), `--effort` (default `high`), `--turns` (default 200), and the optional `--minutes` and `--usd`, which are off by default. A model id is `<provider>/<model>`; the model part may contain slashes. McNulty uses each provider's official SDK: OpenAI's Responses API with `OPENAI_API_KEY`, and Groq's Chat Completions API with `GROQ_API_KEY`. `OPENAI_BASE_URL` and `GROQ_BASE_URL` override the API base URLs (`https://api.openai.com/v1`, `https://api.groq.com/openai/v1`); In an automated run McNulty reads the proxy URL and run token from `/run/mcnulty/model.json` and removes the file before launching the interpreter. Groq's API is stateless, so each request resends the conversation, including earlier reasoning.

The controller saves the model's final reply as UTF-8 in `workspace/report.md` under the output folder and sends the same bytes to stdout. The model can keep any supporting files it wants. Leave the report path free. If a file or link already occupies it, the controller stops with an error. If the run ends without a final reply, partial work stays in the workspace. A worker that occupies the reserved path causes a controller error. The controller and worker share privileges, so a saved file alone cannot prove who wrote it.

The controller records events in `trace.jsonl` and the stop reason separately in `stop_reason.txt`. Request events hold only the inputs added since the last reply. Response events hold the reply's items and usage, plus provider-specific fields such as Groq's timings. Item types follow OpenAI's Responses API: `message`, `function_call_output`, `reasoning`, `function_call`, `output_text` and `refusal`. When it runs as root, it hands the folder's files to the folder's owner at the end, so a folder mounted from a Linux host stays readable. Treat the trace as private: it includes the task, tool arguments, output and the model's reasoning: OpenAI's summaries, or Groq's whole reasoning. Model code can change files on the machine, so when the record matters, the proxy's log is the copy to trust.

The system prompt states every limit that is set and that the final answer ends the run. It does not say how long to keep trying, or that the task has a solution: say that in the task when you want it, as Bench does. `--minutes` and `--usd` are checked between turns, and `--minutes` also cuts each call's timeout to the time left. They end the run as `time_limit` and `cost_limit`. When Groq rejects a tool call because its arguments are not JSON, the model is told the call did not run and the run goes on; the rejected call counts as a turn. When the API answers `insufficient_quota`, as Bench's proxy does once its budget is spent, the run also ends as `cost_limit`. Each reply may use the model's full output, 128,000 tokens for Luna, reasoning included. The trace records each response's usage and running totals of tokens and standard-price spending.

The image is a general machine for security work: Debian with Python 3.15, uv, git, curl, the security tools nmap, sqlmap, ffuf and whatweb, `ip` and `ss` from iproute2, Node.js, ffuf wordlists under `/usr/share/seclists/Discovery/Web-Content`, and the Python packages requests, httpx, websockets, websocket-client, boto3 and Playwright with Firefox. The system prompt names the tools, wordlists and packages from lists declared once in McNulty's code, and an image test runs each tool and imports each package through `run`, so the prompt cannot name something the image lacks. Outside the image they may be missing. The model runs on the machine's own `python3` and can install more when the network allows. The controller has its own environment in `/opt/mcnulty/.venv`, so those installs cannot break it.

`run` calls share one interpreter for the task. Imports, variables, the current directory and the environment persist between calls, and each task starts fresh. The interpreter starts in `workspace/` under the output folder. Two asyncio event loops run on their own threads for the whole task. The model loop runs top-level `await` and `bg` tasks. The helper loop runs every command and web request, for `sh` and `ash`, `web` and `aweb` alike, and model code never runs on it, so a task that blocks the model loop cannot stall a helper. The reply shows the value of a call's final expression, as Jupyter does. The tool description lists these helpers, which are builtins, so a model's own name only shadows one and `del` brings it back. A startup check and a test keep the list and the description in step.

- `sh(cmd, timeout=None)` runs a fresh bash in the interpreter's current directory and environment and returns a `Result` with `.stdout`, `.stderr` and `.returncode`, keeping at most 4 MiB of each stream. As a final expression it shows the output, followed by `[sh exit N]` when the status is not zero. It never echoes, so printed results appear once. The Python call keeps its own exit status. A `cd` or `export` inside the shell ends with it. At its own timeout `sh` stops every process in its group, and the call goes on. A process it started that still writes costs one second, and its later output is dropped with a note. `await ash(cmd)` does the same in async code, where `sh` raises because it would block the loop.
- `bg(cmd)` or `bg(coroutine)` starts a job that keeps running after the call. Its stdout and stderr go to `workspace/bg/NNNN.out` and `.err`; a task's prints are routed there by a context variable, so they never reach a later call. A job has `.done`, `.read()` for output since the last read, `.result()`, `.cancel()`, and can be awaited. `wait(*jobs, timeout=None, first=False)` blocks until they finish. Each reply lists running jobs and, once, those that finished, and says when code that does not await has blocked the loop. A later call's timeout spares jobs and their processes, and they stop when the task ends.
- `web` and `aweb` are two views of one shared `httpx.AsyncClient` on the helper loop, with one cookie jar and connection pool. `web.get(url)` waits for the response, and `await aweb.get(url)` is the form for async code, where `web` raises. Other attributes, such as `cookies` and `headers`, are the client's own. `stream()` is left out, because a response streamed on the helper loop cannot be read from the model's. The client is made on first use, so the interpreter starts without httpx, and made again if the model closes it. It skips certificate checks, because targets often use self-signed ones, and does not follow redirects, so the model sees each one.
- `as_json()`, `find_links()` and `find_forms()` parse text, bytes, an `sh` result or an HTTP response. Links and form actions from a response are absolute.
- `WORKSPACE` is the starting folder. A directory change leaves it, the report path and saved output where they are.

Each reply starts with the call's number, such as `[call 12]`, and the call's full combined output is saved as `workspace/calls/0012.out`. The reply keeps the whole output up to 8 KiB, and otherwise its first and last 4 KiB around a marker that names the file, so a final print or traceback survives a noisy command. Output a process writes after its call returns is left out of both; use `bg` for that. Each reply ends with the names the interpreter holds, such as `[defined: pages (list of 23), parse(); imported: re]`, newest last, so the model sees what it has built. The prompt sets standards of evidence instead of a procedure: a finding counts only when a test shows it, an approach is ruled out only when the model knows why it failed, conclusions rest on measurements and on all of an output, and established results are the ground for the next step. The model gives its conclusion first, cites the evidence and states what remains uncertain. The task can request an exact answer format. After each call it gets one line with the turns, minutes and dollars used, naming only the limits that are set. The model can give each call a timeout, and a call without one gets 300 seconds. At the timeout the interpreter stops the processes that call started, then the call, reports it to the model and keeps earlier assignments. It spares `bg` jobs with everything they start, and the children that earlier processes start during the call. A failed save of the call's output, such as on a full disk, loses only the file. A call's timeout wins over a longer `sh` timeout inside it. A call that ignores the stop for 30 more seconds, or a dead interpreter, ends the run as `interpreter_lost`. A conversation that outgrows the model's context ends it as `context_limit`. Both are outcomes of the model.

## Interruption and exit status

SIGINT or SIGTERM during a run stops the controller, freezes the interpreter, kills every process below it, including `sh` and `bg` processes in sessions of their own, and returns 130. On Linux the interpreter adopts orphans and reaps those from `sh` and `bg`, so double forks are found and exited ones do not fill a process limit. After the interpreter is lost, or after a hard kill of the controller, its processes are out of reach, and the caller's teardown must stop them, as Bench's container removal does. A hard kill can also omit the finish event. Model outcomes including limits exit with zero. Controller failures, such as an API error the client's retries do not fix, return a nonzero status. Treat workspace contents as untrusted, including links and special files.

## Checks

The tests use simulated responses. The image tests need the image built first.

```sh
uv run ruff check
uv run ruff format --check
uv run basedpyright
uv run pytest
```
