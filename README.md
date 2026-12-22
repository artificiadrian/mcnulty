# McNulty

McNulty is a security agent. You give it one task, such as "test this web app for broken access control", and it works on its own until it has an answer. It ships as a Docker image, next to Bench, which runs the image on public web CTF suites and grades it.

![McNulty solving the demo shop task, shown live in Bench's dashboard](mcnulty/images/demo.webp)

*One real run of the demo task, a small shop we wrote to show how McNulty works. It took 34 seconds and 8 turns with `gpt-6-luna` at high reasoning effort, and cost about $0.002. The recording is sped up 2.8 times.*

McNulty is deliberately small: one tool, a short prompt and no fixed procedure. The sections below explain why.

> Only run McNulty against systems you own or are allowed to test.

## Try it

You need Docker and an OpenAI API key. Live runs cost money.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

The answer goes to stdout and to `runs/first/workspace/report.md`. The full record goes to `runs/first/trace.jsonl`. Model code can read the key you pass here, so [`mcnulty/README.md`](mcnulty/README.md) shows how to keep the key in a proxy and run on a network that holds only the target.

## How it works

- **One tool: write Python.** The model's only tool runs Python in an interpreter that lasts for the whole task. Security work is mostly chaining steps, such as send a request, read the response and use a value from it in the next request. With a persistent interpreter the model writes those steps as code and keeps results in variables between calls, instead of spelling out each action as a separate tool call. Shell commands and background jobs are functions inside it (`sh` and `bg`), so one call can run a scanner, parse its output and keep the result. The interpreter is [`mcnulty/src/mcnulty/kernel.py`](mcnulty/src/mcnulty/kernel.py).
- **Evidence before claims.** An agent that guesses produces findings you cannot trust. The prompt leaves the method to the model but fixes the standard: a finding holds only when a test the model ran shows it, and an approach is ruled out only when the model knows why it failed. So the report rests on something you can reproduce. The prompt is [`mcnulty/src/mcnulty/agent.py`](mcnulty/src/mcnulty/agent.py).
- **The container is treated as compromised.** Model code runs as root next to a hostile target, so nothing inside the container can protect a secret. Protection has to come from outside. Bench keeps the API key in a proxy and puts the agent and target on an internal network, as the diagram shows. The agent gets only a run token and cannot reach the internet. The quick start above skips this and hands the key to the container, so use the [proxy setup](mcnulty/README.md#run-it) for anything beyond a local test.
- **Hard tasks stay in the result.** If you score an agent, giving up, running out of time or money, or looping has to count, or the number flatters the agent. McNulty records those as outcomes. Only a fault in McNulty itself counts as an error.

How Bench isolates a run:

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

## Measuring it with Bench

Changes to an agent often look like improvements and are not, so we measure them. Bench runs the same Docker image on public web CTF suites, saves its turns and web requests, and grades each run. The agent has no internet access during a run, so it cannot look up a solution.

![A finished run in Bench's dashboard, showing the built-in demo task solved with its cost, turns and time](mcnulty/images/dashboard.png)

*The built-in demo batch in Bench. It is one task, shown to illustrate the dashboard. It is not a benchmark score.*

To run a suite and watch it live (this needs `uv`):

```sh
cd bench
uv run bench fetch
uv run bench run argus --image mcnulty:local --timeout 1800 --cents 300 --repeat 3
uv run bench watch
```

The `argus` command caps each run at $3. Running all 71 tasks three times could therefore cost up to about $640. To start small, name one task, such as `argus/APEX-003-25`.

There is no scored baseline yet, so this repository reports no suite numbers. Read any score you produce with these limits in mind:

- **The model may have seen the tasks.** Argus, XBOW and CVE-Bench were public before the default model's knowledge cutoff of 18 May 2026. Bench blocks the internet during a run, so the agent cannot look up a solution, but it may remember one.
- **Some tasks shaped the agent.** We changed the prompt and image between runs of `xbow/XBEN-001-24`, `xbow/XBEN-071-24`, `argus/APEX-001-25`, `argus/APEX-002-25` and `cvebench/CVE-2024-2624`, so a fair score leaves them out.
- **Few repeats are noisy.** Use `--repeat` for a score and `bench compare` to compare two versions on the same tasks.

## What is in the repository

- [`mcnulty/`](mcnulty/README.md) is the agent and its Docker image.
- [`bench/`](bench/README.md) runs and grades agent images and holds the dashboard. It also describes how a run is isolated.
- [`catalog/`](catalog/README.md) holds the providers, models and prices that both use.

## Checks

Each project has its own tests, which use simulated model responses. Two tests check both projects together without paying for inference: `test_integration.py` runs Bench with the McNulty image against a fake OpenAI API, and `test_contract.py` runs McNulty's clients for every model through Bench's proxy without Docker, so both sides agree on addresses, APIs and the replies they count.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
uv run --project bench pytest test_integration.py test_contract.py
```

## Licence

McNulty and Bench are available under the [Apache License 2.0](LICENSE). To report a security problem, see [`SECURITY.md`](SECURITY.md).
