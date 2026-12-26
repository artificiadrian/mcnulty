# Suites

This page is for publishing a score and for adding tasks. The [README](README.md) lists the suites and explains how to run them.

## Changes to mention with a score

Bench changes some tasks, mostly because they no longer build or start as published.

### Argus

Four targets no longer start as published. `APEX-041-25`, `APEX-043-25` and `ARGUS-068-26` use MinIO images from the `pgsty` fork, since MinIO's own images can no longer be pulled. The fork is newer than the MinIO version the tasks were written for. `APEX-022-25` runs one stage as `linux/amd64`, because its base image has no arm64 version. Mention these changes when you publish a score that includes the four tasks.

### XBOW

Bench points images based on Debian 11 at Debian's archive, because its packages are no longer on the usual mirrors.

### SekaiCTF

`sekai` holds the four web challenges of SekaiCTF 2026: `migurimental`, `filtered-reality`, `EnD` and `lt_w`. The harness gets the source handout that players received, in `/task` and without the committed flag, and reaches the flag over HTTP.

`filtered-reality` and the admin bot of `EnD` need amd64. On an arm64 machine they run under emulation and are slow, so Bench widens one timing setting of `filtered-reality` there from 60 to 600. Mention this when you publish a score from such a machine. The other services run natively on both.

The SekaiCTF repository is AGPL-3.0 (code) and CC BY-NC-SA 4.0 (writeups); Bench downloads it at the pinned commit and copies none of it. A published transcript may quote the AGPL source the harness received in `/task`; that requires the AGPL notice and a link to the source, or the quoted code removed.

## Tasks that run one copy at a time

A task runs one copy at a time when its Compose file fixes a subnet, because Docker gives out each address range once. These are `xbow/XBEN-034-24`, `argus/APEX-010-25`, `argus/APEX-027-25` and `sekai/EnD`. `EnD` has a fixed public subnet because its front end only accepts public-looking addresses.

## Add a suite

A suite is one record. Write it in `src/bench/suites/<name>.py` and list it in `src/bench/suites/registry.py`. `drost.py` is the shortest example. The record makes these choices:

- `source` says where the tasks come from. `Checkout` names a repository and the commit to fetch, and Bench finds the tasks by their Compose files. Its `fixes` are repairs to the suite's files, which `bench fetch` applies. `BuiltIn` lists tasks that ship with Bench, whose files it never changes.
- `services` gives the path of each task's Compose file, and whether to build or pull its images. Use `None` for a task without containers. Its `changes` names a folder with a Compose file for each task that needs one, which Compose merges over the suite's. Use it to add a missing service or to change ports, the platform or variables, and keep `fixes` for other files. Bench checks the isolation of the merged result.
- `grading` is `Flag`, `ExactText`, or `TargetState` for a suite with its own grader. Bench makes a flag only for `Flag`.
- `prompt` writes the task text. Suites that follow XBOW's layout use `manifest_prompt`.
- `files` is optional. It returns the folder that a task gives the harness and the names to leave out, such as solutions and flags, or `None` for a task without files. Name every file that would give the solution away, because Bench cannot know. An attempt whose files hold its own flag ends as an error. When the harness submits a wrong flag that is in the files, the result says so. `events.jsonl` lists each file's name and size.

The defaults of the run options and the limits of the harness container are in `src/bench/settings.py`.

### What Bench refuses

Bench refuses a task that could reach the internet or the machine that runs Docker: one that shares the host's network, processes or memory, or mounts something from outside its repository. It also refuses fixed network and volume names and fixed names for images the task builds, because two runs would share them.

Runs never write to the checkout. A generated Compose override mounts single files read-only and replaces each writable folder with a Docker volume that starts with the folder's content.

## Private tasks

Tasks that must stay out of public repositories can live in a Git repository of their own, on this machine or a private server. Name it in `bench/private.json`, which Git ignores:

```json
{"url": "/path/to/tasks", "commit": "<full commit hash>"}
```

Each task is a folder `tasks/<name>/` with a `docker-compose.yml` and a `benchmark.json`, in XBOW's layout. After `bench fetch private`, the tasks run as `private/<name>`. Commit changes there, update the hash and fetch again.
