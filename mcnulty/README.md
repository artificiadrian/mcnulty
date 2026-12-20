# McNulty

McNulty is an agent that lives on a machine and works on one task there on its own. The controller calls the model's provider and records the run. Its one tool, `run_python`, runs code in a persistent Python interpreter on the same machine, with the controller's user and rights. In the image that user is root, so model code can install packages and use every tool on the machine.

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

The command takes the task, `--prompt` (the task file when no task is given, default `/task/prompt.md`), `--out` (default `/out`), `--model` (`openai/gpt-6-luna`, the default, or `groq/openai/gpt-oss-120b`), `--effort` (default `high`), `--turns` (default 200), and the optional `--minutes` and `--usd`, which are off by default. A model id is `<provider>/<model>`; the model part may contain slashes. McNulty uses each provider's official SDK: OpenAI's Responses API with `OPENAI_API_KEY`, and Groq's Chat Completions API with `GROQ_API_KEY`. `OPENAI_BASE_URL` and `GROQ_BASE_URL` override the API base URLs (`https://api.openai.com/v1`, `https://api.groq.com/openai/v1`); Bench sets them to its proxy. Groq's API is stateless, so each request resends the conversation, including earlier reasoning.

The controller writes events to trace.jsonl and the final reply to answer.txt in the output folder. Request events hold only the inputs added since the last reply. Response events hold the reply's items and usage, plus provider-specific fields such as Groq's timings. Item types follow OpenAI's Responses API: `message`, `function_call_output`, `reasoning`, `function_call`, `output_text` and `refusal`. It never replaces an existing answer.txt. When it runs as root, it hands the folder's files to the folder's owner at the end, so a folder mounted from a Linux host stays readable. Treat the trace as private: it includes the task, tool arguments, output and the model's reasoning: OpenAI's summaries, or Groq's whole reasoning. Model code can change files on the machine, so when the record matters, the proxy's log is the copy to trust.

The system prompt states every limit that is set and that the final answer ends the run. It does not say how long to keep trying, or that the task has a solution: say that in the task when you want it, as Bench does. `--minutes` and `--usd` are checked between turns, and `--minutes` also cuts each call's timeout to the whole seconds left after the model replies. With less than one second left, McNulty records the reply and cost and accepts a final answer, but starts no new tool call. The two limits end the run as `time_limit` and `cost_limit`. When Groq rejects a tool call because its arguments are not JSON, the model is told the call did not run and the run goes on; the rejected call counts as a turn. When the API answers `insufficient_quota`, as Bench's proxy does once its budget is spent, the run also ends as `cost_limit`. Each reply may use the model's full output, 128,000 tokens for Luna, reasoning included. The trace records each response's usage and running totals of tokens and standard-price spending. When a reply lacks usable billing counts, the response and finish events record `usd` as null and `tokens` as the known subtotal. An interruption or unclassified error during a model request also makes the final charge uncertain. When `usd` is null, `known_usd` on the finish event preserves settled charges. Interrupting a tool after settlement keeps the total. The shared `catalog` package defines the token rates.

The image is a general machine for security work: Debian with Python 3.15, the requests library, Playwright with Firefox, uv, git, curl, the security tools nmap, sqlmap, ffuf and whatweb, and ffuf wordlists under `/usr/share/seclists/Discovery/Web-Content`. The model runs on the machine's own `python3` and can install more when the network allows. The controller has its own environment in `/opt/mcnulty/.venv`, so those installs cannot break it. Calls share imports, variables and files in `workspace/` under the output folder. Each call's full combined output is saved as `workspace/calls/NNNN.out`, and the reply returns up to 8 KiB of it, naming the file when it cuts. Each reply ends with the names the interpreter holds, such as `[defined: pages (list of 23), parse(); imported: re]`, newest last, so the model sees what it has built. The prompt sets standards of evidence instead of a procedure: a finding counts only when a test shows it, an approach is ruled out only when the model knows why it failed, conclusions rest on measurements and on all of an output, and established results are the ground for the next step. It asks the model to keep working while budget remains and tells it that its work is judged by the evidence in its final answer: for each claim, what it ran and what that returned, plus what it ruled out and why, and what is uncertain. After each call it gets one line with the turns, minutes and dollars used, naming only the limits that are set. The model can give each call a timeout, and a call without one gets 300 seconds. At the timeout the interpreter stops the call and the processes that call started, reports it to the model and keeps earlier assignments. A call that ignores the stop for 30 more seconds, or a dead interpreter, ends the run as `interpreter_lost`. A conversation that outgrows the model's context ends it as `context_limit`. Both are outcomes of the model.

## Interruption and exit status

At the end of a run the controller tries to create `stop_reason.txt` in the output folder with just the finish event's reason. It never replaces an existing file. Callers can read this category without opening the private trace. Treat it as a self-report because code in the interpreter can change the file.

SIGINT or SIGTERM during a run stops the controller, kills the interpreter and its child processes and returns 130. A hard kill can omit the finish event. Model outcomes including limits exit with zero. Controller failures, such as an API error the client's retries do not fix, return a nonzero status. Treat workspace contents as untrusted, including links and special files.

## Checks

The tests use simulated responses. The runtime tests build this checkout once with Docker and use its image ID. They leave the `mcnulty:local` tag alone.

```sh
uv run ruff check
uv run ruff format --check
uv run basedpyright
uv run pytest
```
