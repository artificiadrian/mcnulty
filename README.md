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
  <img alt="McNulty solving the demo shop task, shown live in the dashboard" src="mcnulty/images/demo.webp" width="100%">
</p>

<p align="center">
  <sub>A real run against a small demo shop we wrote: 8 turns, 34 seconds, about $0.002 with <code>gpt-6-luna</code>. Shown at 2.8× speed.</sub>
</p>

McNulty gives a model a Python interpreter, a toolbox and a target, then stays out of its way. The model probes the app, writes its own exploits and ends with a written report.

## Quick start

You need Docker and an OpenAI API key. Live runs cost money.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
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

scan = bg(f"ffuf -u http://shop:3000/FUZZ -w {words}")   # keeps running between calls
```

The next call still has `alice`, logged in, and `scan`, still running.

<table>
<tr>
<td width="50%" valign="top">

### One persistent interpreter

Security work chains steps: send a request, take a value from the reply, use it in the next one. Code does that in a single call, and variables carry the results forward. Shell commands and background jobs are [functions in the same interpreter](mcnulty/src/mcnulty/kernel.py).

</td>
<td width="50%" valign="top">

### Evidence for every finding

A guess wastes the reader's time. The [prompt](mcnulty/src/mcnulty/agent.py) leaves the method to the model and sets the standard: a finding counts when a test the model ran shows it.

</td>
</tr>
<tr>
<td width="50%" valign="top">

### A ready toolbox

The image includes `nmap`, `sqlmap`, `ffuf`, `whatweb` and Playwright with Firefox, next to `httpx` and `requests`. The model can install more when the network allows it.

</td>
<td width="50%" valign="top">

### Failures are recorded

Giving up or running out of turns, time or money is saved as the outcome of a run, so hard tasks stay visible in the results.

</td>
</tr>
</table>

## Isolation

Model code runs as root next to a hostile target, so McNulty treats its own container as compromised and leaves protection to what surrounds it. In the proxy setup, the agent gets a run token while the API key stays in the proxy, and its network has no route to the internet.

```mermaid
flowchart LR
    api["Model API<br/>(on the internet)"]
    subgraph host["Your machine, running Docker"]
      proxy["Model proxy<br/>holds the API key<br/>counts spending"]
      subgraph net["Internal network, with no route to the internet"]
        agent["McNulty container<br/>model code, running as root"]
        target["Target app"]
      end
    end
    agent -->|"model calls, with a run token only"| proxy
    agent -->|"HTTP"| target
    proxy -->|"the only way out"| api
```

## Benchmark

The repository includes a benchmark that shows whether a change to McNulty helps. It runs the agent on public web CTF tasks, records each run and grades it.

![A finished run of the demo task in the dashboard, with its cost, turns and time](mcnulty/images/dashboard.png)

```sh
cd bench                # needs uv
uv run bench fetch
uv run bench run argus/APEX-003-25 --image mcnulty:local --timeout 1800 --cents 300
uv run bench watch      # the live dashboard
```

There is no scored baseline yet, so this page reports no benchmark numbers. [`bench/README.md`](bench/README.md) covers the suites, grading and dashboard.

<details>
<summary><b>How to read a score</b></summary>

<br>

- **The model may have seen the tasks.** Argus, XBOW and CVE-Bench were public before the default model's knowledge cutoff of 18 May 2026. Runs have no internet access, so the agent cannot look up a solution, but the model may remember one.
- **Some tasks shaped the agent.** We changed the prompt and image between runs of `xbow/XBEN-001-24`, `xbow/XBEN-071-24`, `argus/APEX-001-25`, `argus/APEX-002-25` and `cvebench/CVE-2024-2624`, so a fair score leaves them out.
- **Few repeats are noisy.** Use `--repeat` for a score and `bench compare` to compare two versions on the same tasks.
- **Whole suites cost money.** Argus has 71 tasks. Three repeats at `--cents 300` could cost up to about $640.

</details>

## Development

| Folder | What it holds |
|---|---|
| [`mcnulty/`](mcnulty/README.md) | The agent and its image |
| [`bench/`](bench/README.md) | The benchmark and its dashboard |
| [`catalog/`](catalog/README.md) | Providers, models and prices that both use |

Each project has its own tests with simulated model responses. Two more check that the projects work together, also without paying for a model:

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
uv run --project bench pytest test_integration.py test_contract.py
```

Report security problems as described in [`SECURITY.md`](SECURITY.md). McNulty is available under the [Apache License 2.0](LICENSE).
