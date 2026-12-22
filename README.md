# McNulty

McNulty is a security agent. You give it a task, such as "test this web app for broken access control", and it works on its own until it has an answer. It ships as a Docker image, next to Bench, which measures it on public CTF suites.

![McNulty solving the demo shop task, shown in Bench](mcnulty/images/demo.webp)

*One real run of the demo task, a small shop we wrote to show how McNulty works. It took 34 seconds and 8 turns with `gpt-6-luna` at high effort, and cost about $0.002. The animation is sped up 2.8 times.*

## Try it

You need Docker and an OpenAI API key. Live runs cost money.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

The answer goes to stdout and to `runs/first/workspace/report.md`. The full record goes to `runs/first/trace.jsonl`. Model code can read the key you pass here, so [`mcnulty/README.md`](mcnulty/README.md) shows how to keep it in a proxy.

## Philosophy

- **One tool.** The model writes Python in an interpreter that lasts for the whole task. Shell commands and background jobs are functions inside it, so one call can run a scanner, parse its output and keep the result.
- **Evidence over procedure.** The prompt says what counts as a finding and leaves the method to the model. A finding needs a test that shows it.
- **Assume the machine is compromised.** The target is hostile and model code runs as root. The key, the network boundary and the wall to the host belong outside the container.
- **Hard tasks stay in the score.** Running out of time, money or context is a recorded result. Only McNulty's own failures count as errors.

## Results

There is no scored baseline yet. The screenshot below compares two small development batches and is not a score.

![Bench comparing two development batches](mcnulty/images/bench.png)

To run a suite and watch it live (this needs `uv`):

```sh
cd bench
uv run bench fetch
uv run bench run argus --image mcnulty:local --timeout 1800 --cents 300 --repeat 3
uv run bench watch
```

Read any score with these limits in mind:

- **The model may have seen the tasks.** Argus, XBOW and CVE-Bench were public before the default model's knowledge cutoff of 18 May 2026. Bench blocks the internet, so the agent cannot look up a solution during a run, but it may remember one.
- **Some tasks shaped the agent.** The prompt and image changed between runs of `xbow/XBEN-001-24`, `xbow/XBEN-071-24`, `argus/APEX-001-25`, `argus/APEX-002-25` and `cvebench/CVE-2024-2624`, so reported scores leave them out.
- **Few repeats are noisy.** Compare versions on the same tasks with `bench compare`.

## What is in the repository

- [`mcnulty/`](mcnulty/README.md) is the agent and its image.
- [`bench/`](bench/README.md) runs and grades agent images, and has the dashboard. It also covers how runs are isolated.
- [`catalog/`](catalog/README.md) holds the models and prices both use.

## Checks

Each project has its own tests, which use simulated model responses. Two tests check both projects together without paying for inference: `test_integration.py` runs Bench with the McNulty image against a fake OpenAI API, and `test_contract.py` runs McNulty's clients for every model through Bench's proxy without Docker, so both sides agree on addresses, APIs and the replies they count.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
uv run --project bench pytest test_integration.py test_contract.py
```
