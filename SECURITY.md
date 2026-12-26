# Security

Report a vulnerability in McNulty or its benchmark privately through [GitHub's report form](https://github.com/artificiadrian/mcnulty/security/advisories/new). Please do not open a public issue for it. Say which commit you used, what happened and how to repeat it. Remove API keys and other people's data from logs before you send them.

Only the current `main` branch gets fixes.

## What counts

McNulty runs code written by a model, as root, inside its container. That is how it works, so code execution or root inside the container is expected. These are vulnerabilities:

- Code in the container gets the model API key from the proxy, or spends past the budget in a way the [documentation](bench/HARNESS.md#model-proxy) does not describe.
- During a benchmark run, the agent reaches the internet other than through the model proxy and the Python package gateway, or a target reaches the internet at all.
- During a benchmark run, the agent or a target reaches the host.
- Output from a run, or a page that shows it, executes code on the host or in the browser of the person viewing the dashboard.

An agent that is given an API key directly can read it. [`mcnulty/README.md`](mcnulty/README.md#run-it) shows the proxy setup that avoids this.

If McNulty finds a flaw in someone else's software, report it to the people who maintain that software.
