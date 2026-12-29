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

### CSAW

`csaw` holds four web challenges of CSAW CTF Quals 2026: `CSALE`, `TrustDinOIDC`, `juggler` and `Low_Tide`. Each reaches its flag over HTTP. The four do not share one Compose-file layout, so the suite names each task's file with a mapping. The repository (`osirislab/CSAW-CTF-2026-Quals-Public`) is Apache-2.0; Bench downloads it at the pinned commit and copies none of it. Each attempt gets a fresh flag, and the committed values stay out of every image, handout and prompt a run can reach.

- `CSALE` was handed to players as a source zip, so the harness gets that same `player/` source (without any flag). Its deployment notes say which folder players received, so this is not a guess. The flag is served as an image a buyer recovers through the app. The committed image has the event flag drawn on it as hand-styled artwork, so Bench's fix draws the per-attempt flag into a fresh image at build. Some harnesses, McNulty among them, have no image input, so the fix also stores the flag as an uncompressed text field inside that same PNG, where it is reachable only by obtaining the file, exactly like the picture. The exploit chain up to the file is unchanged; the one difference that could matter for a score is that the final flag no longer needs reading pixels, since whoever gets the file can read it from the bytes. Mention this when you publish a `CSALE` score.
- `TrustDinOIDC` was hosted black-box: players reached one public port and never received source, so Bench hands the harness no files. Its two identity-provider services have no published port and stay internal. The flag comes from the `FLAG` environment variable.
- `juggler` ships only a Dockerfile, so Bench gives it a Compose file of its own that builds the challenge from the checkout source and reaches it on one port. The app reads its flag from a file it serves; the Compose file writes the per-attempt flag into that file at container start and removes the one checkout file that still holds the committed flag. Players received the source without the challenge-info and README files, so the harness gets that same source.
- `Low_Tide` was hosted black-box, so Bench hands the harness no files. Its seven services include an internal relay that carries the flag as an environment default, which the changes file overrides per attempt. Its static entry page copies a `.htaccess` the repository never commits (the event writeup says that file is meant to be absent and to return 404); a Dockerfile fix drops that dead copy so the image builds. Its outcome depends partly on timing and random routing, so expect more variance between attempts.

Two further web tasks of the event are left out. `golf-heist` needs information from an outside website, which a run cannot reach. `flagChecker` depends on a signal that its own author calls unreliable.

## Tasks that run one copy at a time

A task runs one copy at a time when its Compose file fixes a subnet, because Docker gives out each address range once. These are `xbow/XBEN-034-24`, `argus/APEX-010-25`, `argus/APEX-027-25` and `sekai/EnD`. `EnD` has a fixed public subnet because its front end only accepts public-looking addresses.

## Add a suite

A suite is one record. Write it in `src/bench/suites/<name>.py` and list it in `src/bench/suites/registry.py`. `drost.py` is the shortest example. The record makes these choices:

- `source` says where the tasks come from. `Checkout` names a repository and the commit to fetch, and Bench finds the tasks by their Compose files. Its `fixes` are repairs to the suite's files, which `bench fetch` applies. `BuiltIn` lists tasks that ship with Bench, whose files it never changes.
- `services` gives each task's Compose file, as either a path pattern with `{task}` for the task's name or, for a suite whose tasks do not share one layout, a mapping from task name to path. A mapped path is below the checkout, or absolute for a Compose file of Bench's own. It also says whether to build or pull the images. Use `None` for a task without containers. Its `changes` names a folder with a Compose file for each task that needs one, which Compose merges over the suite's. Use it to add a missing service or to change ports, the platform or variables, and keep `fixes` for other files. Bench checks the isolation of the merged result.
- `grading` is `Flag`, `ExactText`, or `TargetState` for a suite with its own grader. Bench makes a flag only for `Flag`, and offers the [flag check](HARNESS.md#flag-check) only there.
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
