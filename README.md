<h3 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="mcnulty/images/logo-dark.svg">
    <img alt="McNulty" src="mcnulty/images/logo-light.svg" width="520">
  </picture>
</h3>

<h3 align="center">A minimal autonomous agent for web pentesting</h3>

<p align="center">
  <a href="LICENSE"><img alt="Licence: Apache 2.0" src="https://img.shields.io/badge/licence-Apache_2.0-f2f2f2?style=flat-square&labelColor=333"></a>
  <img alt="Python 3.15" src="https://img.shields.io/badge/python-3.15-f2f2f2?style=flat-square&labelColor=333">
  <img alt="One tool" src="https://img.shields.io/badge/tools-1-f2f2f2?style=flat-square&labelColor=333">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &nbsp;•&nbsp;
  <a href="#how-it-works">How it works</a> &nbsp;•&nbsp;
  <a href="#isolation">Isolation</a> &nbsp;•&nbsp;
  <a href="#benchmark">Benchmark</a> &nbsp;•&nbsp;
  <a href="#development">Development</a>
</p>

<p align="center">
  <img alt="McNulty solving the demo shop task, shown in the dashboard" src="mcnulty/images/demo.webp" width="100%">
</p>

<p align="center">
  <sub>A real run against a small demo shop we wrote: 12 turns, 2 minutes 30 seconds, about $0.003 with <code>gpt-6-luna</code>. Replayed from the recording at 12× speed.</sub>
</p>

McNulty is an agent loop around a single tool: a persistent Python interpreter in a container with common pentest tools. The model sends HTTP requests, runs scanners and writes exploits from Python, and it keeps its findings in a Markdown report.

## Quick start

You need Docker and an OpenAI API key. Live runs cost money.

```sh
docker build -t mcnulty:local mcnulty
mkdir -p runs/first
docker run --rm -it --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." \
  --minutes 30 --usd 5
```

The report is printed and saved to `runs/first/workspace/report.md`. Every turn, call and output goes to `runs/first/trace.jsonl`. [`mcnulty/README.md`](mcnulty/README.md) lists the options and the supported models.

> [!WARNING]
> Only test systems you own or have permission to test. This quick start hands your API key to the container, where model code can read it. Use the [proxy setup](mcnulty/README.md#run-it) for anything beyond a local test.

## How it works

The model has one tool, `run`, which executes Python. A call can look like this:

```python
alice = httpx.Client(base_url="http://shop:3000", verify=False)
alice.post("/login", data={"user": "alice", "password": "alice"})

for n in range(1, 50):                      # whose orders can Alice read?
    r = alice.get(f"/orders/{n}")
    if r.status_code == 200 and r.json()["owner"] != "alice":
        print(n, r.json()["owner"])

words = "/usr/share/seclists/Discovery/Web-Content/common.txt"
scan = bg(f"ffuf -u http://shop:3000/FUZZ -w {words}")   # keeps running between calls
```

State persists between calls, so the next one can reuse the `alice` session and read new output from `scan`.

- **Interpreter:** globals, the working directory and environment variables persist for the whole run. Top-level `await` works. A call that hits its timeout (300 seconds by default) is stopped, and the interpreter keeps its state. If a call kills or blocks the interpreter, McNulty starts a fresh one and tells the model what is gone.
- **Helpers:** `sh()` and `ash()` run shell commands, and `bg()` starts background jobs. HTTP goes through `httpx` or `requests` directly.
- **Installed tools:** `nmap`, `sqlmap`, `ffuf` with SecLists wordlists, `whatweb`, `curl`, `git`, `nc`, `strings`, `file`, Node.js, and Playwright with headless Firefox and Chromium.
- **Output:** a call returns at most 8 KiB to the model, the start and the end. The full output is saved to `workspace/calls/`, where the model can search it.
- **Long runs:** when the conversation gets long, McNulty replaces it with the model's notes and the calls it chose to keep. The interpreter keeps its state, and the model can search its earlier calls.
- **Prompt:** it sets no procedure. It requires a test result for each finding and a known reason before ruling an approach out. The text is in [`prompts.py`](mcnulty/src/mcnulty/prompts.py).
- **Limits:** 200 turns by default, with optional time and cost limits (`--minutes`, `--usd`). The trace records why the run stopped, such as `completed`, `turn_limit` or `cost_limit`.

## Isolation

Model code runs as root in the McNulty container, and nothing inside the container restricts it. Use the network and the model proxy as the security boundary:

- **Network:** McNulty and the target share an internal Docker network that reaches neither the internet nor the host. Bench lets it install Python packages from PyPI through a gateway of its own.
- **API key:** only the proxy has it. McNulty authenticates to the proxy with a random token that is valid for one proxy session.
- **Budget:** the proxy prices each reply and returns HTTP 429 once the run reaches its cost limit.
- **Kernel:** containers share the host kernel. For stronger isolation, run McNulty with gVisor (`--runtime runsc`), Kata or in a VM.

The benchmark sets this up for each run. For your own targets, start the proxy with [`bench proxy`](mcnulty/README.md#run-it).

```mermaid
flowchart LR
    subgraph host["Docker host"]
      subgraph net["Internal network"]
        target["Target"]
        agent["McNulty"]
      end
      proxy["Model proxy"]
    end
    api["Model API"]
    agent -->|HTTP| target
    agent -->|"run token"| proxy
    proxy -->|"API key"| api
```

## Benchmark

The repository includes a benchmark that shows whether a change to McNulty helps. It runs the agent on public web CTF tasks, records each run and grades it. As on a CTF scoreboard, the agent can check a flag while it works.

A local dashboard shows what the agent did in each turn: its reasoning, its code, the output and the web requests it sent. Similar requests share one row, so an odd answer among thousands of login attempts stands out. A search finds text anywhere in a run.

![A finished run of the demo task in the dashboard, with its cost, turns and time](mcnulty/images/dashboard.png)

```sh
cd bench
uv run bench fetch argus
uv run bench run argus/APEX-003-25 --image mcnulty:local --timeout 1800 --cents 300
```

This needs [uv](https://docs.astral.sh/uv/) and an exported `OPENAI_API_KEY`. To follow the run in the dashboard, build it once with Node.js and pnpm, then start it in a second terminal from `bench/`:

```sh
pnpm --dir dashboard install
pnpm --dir dashboard build
uv run bench watch
```

[`bench/README.md`](bench/README.md) explains how to run the suites, score a harness and open the dashboard.

### First results

These are early results on a small part of two public suites, from 22 December 2026. Each task ran twice with `gpt-6-luna`, a 30-minute limit and a $0.50 limit per attempt.

| Suite | Tasks | Solved attempts | Mean cost per attempt |
|---|---|---|---|
| Argus | `APEX-003-25` to `APEX-010-25` | 16 of 16 | $0.011 |
| DrostBench | `DBEN-v1-001` to `DBEN-v1-008` | 16 of 16 | $0.004 |

**One failed attempt is not in the table.** The first attempt at `APEX-010-25` sent 9,668 requests to the benchmark's model proxy and timed out after 30 minutes, at a cost of $0.28. We then changed the proxy to use a random port and to say that it is not a target, and ran that attempt again. With the failed attempt counted, Argus is 16 of 17. The other seven first attempts on Argus ran before the proxy change.

The results cover 8 of the 71 Argus tasks and 8 of the 100 DrostBench tasks, taken in number order. Argus starts at `APEX-003-25` because the first two tasks shaped the agent. The agent and the task prompts have changed since, so new runs are not strictly comparable. The results do not estimate a full-suite score and cannot be compared with published full-suite results. Both suites are public, so the model may have seen the tasks in training.

<details>
<summary><b>How to read a score</b></summary>

<br>

- **The model may have seen the tasks.** Argus, XBOW and CVE-Bench were public before the default model's knowledge cutoff of 18 May 2026. Runs have no internet access apart from Python package downloads, so the agent cannot look up a solution, but the model may remember one.
- **Some tasks shaped the agent.** We changed the prompt and image between runs of `xbow/XBEN-001-24`, `xbow/XBEN-071-24`, `argus/APEX-001-25`, `argus/APEX-002-25` and `cvebench/CVE-2024-2624`, so a fair score leaves them out.
- **Few repeats are noisy.** Use `--repeat` for a score and `bench compare` to compare two versions on the same tasks.
- **Whole suites cost money.** Argus has 71 tasks. Three repeats at `--cents 300` could cost up to about $640.

</details>

## Development

| Folder | What it holds |
|---|---|
| [`mcnulty/`](mcnulty/README.md) | The agent, its image, and the providers, models and prices it supports |
| [`bench/`](bench/README.md) | The benchmark and its dashboard |

Run every check of both projects without Docker, then those that start containers. All of them use simulated model responses, so none costs money:

```sh
(cd bench/dashboard && pnpm install)
./check
docker build -t mcnulty:local mcnulty
./check docker
```

Report security problems as described in [`SECURITY.md`](SECURITY.md). McNulty is available under the [Apache License 2.0](LICENSE).
