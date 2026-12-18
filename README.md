# McNulty

McNulty is a security agent that ships as a Docker image. You give it one task, such as "test this web app for broken access control", and it works on its own until it has an answer. It writes and runs Python on its machine, uses tools such as nmap, sqlmap, ffuf and a headless browser, and records every step.

The repository has three parts.

- [`mcnulty/`](mcnulty/README.md) is the agent: a small controller, one tool and the image it runs in.
- [`catalog/`](catalog/README.md) holds the providers, models, prices and usage counting that both use, so each is declared once.
- [`bench/`](bench/README.md) runs agent images like McNulty on public web CTF suites (XBOW, Argus, CVE-Bench and Nua-Bench), grades each run and shows the results in a live dashboard.

## How McNulty works

The controller sends the task to the model: `openai/gpt-6-luna` through OpenAI's Responses API by default, or `groq/openai/gpt-oss-120b` through Groq's Chat Completions API. It gives the model a single tool, `run_python`. That tool runs code in a persistent Python interpreter on the same machine, so variables, imports and files carry over from one call to the next. The model installs what it needs, scripts its own attacks and ends the run with a final answer. Time, cost and turn limits are optional, and every outcome is recorded in `trace.jsonl` with usage and spending.

## Isolation and credentials

Treat the agent machine as untrusted. Model code has the controller's rights and can read its environment. A standalone run with a real API key exposes that key to the agent.

Bench supplies a per-run token. It connects the harness to the task network and a separate internal network for the proxy. The proxy also joins Docker's default bridge for outbound access. Other containers on that bridge can reach its port. The proxy requires the token and enforces a soft spending limit. Calls already in flight can cross that limit.

Bench uses the configured Docker runtime by default. A stronger runtime such as gVisor or Kata is optional and applies to the harness. For a manual run, `bench proxy` starts the proxy on a network you supply. You choose the target network and the isolation of the machine.

## Try it

You need Docker, `uv` and an OpenAI API key. Live runs cost money.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
mkdir -p runs/first
docker run --rm --shm-size 256m -e OPENAI_API_KEY --add-host host.docker.internal:host-gateway \
  -v "$PWD/runs/first:/out" mcnulty:local \
  "Test http://host.docker.internal:3000 for broken access control. Login: demo / demo." --minutes 30 --usd 5
```

The final answer goes to stdout and to `runs/first/answer.txt`, and the full record goes to `runs/first/trace.jsonl`. [`mcnulty/README.md`](mcnulty/README.md) shows how to run the same image on an isolated network behind the proxy.

## Measure it

```sh
cd bench
uv run bench fetch
uv run bench run argus --image mcnulty:local --timeout 1800 --cents 300 --repeat 3
uv run bench watch
```

Bench gives the agent no internet, only the task's own network and a model proxy. It observes model calls, plain HTTP traffic and target health from outside the agent. The proxy can only record tool output sent back to it. [`bench/README.md`](bench/README.md) covers suites, scoring and the dashboard.

## Checks

Each project has its own tests, which use simulated model responses. Two tests check both projects together without paying for inference: `test_integration.py` runs Bench with the McNulty image against a fake OpenAI API, and `test_contract.py` runs McNulty's clients for every model through Bench's proxy without Docker, so both sides agree on addresses, APIs and the replies they count.

```sh
docker build -t mcnulty:local -f mcnulty/Dockerfile .
uv run --project bench pytest test_integration.py test_contract.py
```
