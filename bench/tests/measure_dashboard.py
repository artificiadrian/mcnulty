"""Measure the dashboard's server on made-up runs of the largest size. Not a test, so pytest leaves it alone.

    uv run python tests/measure_dashboard.py FOLDER [CASE ...]

FOLDER receives the runs, about 500 MB, and keeps them for the next time. Each case starts a server of its own
and stops it afterwards.
"""

import argparse
import gc
import http.client
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from saved import saved

from bench import paths
from bench.dashboard.api import GC_THRESHOLD, SWITCH_SECONDS, make_app
from bench.locks import batch_lock, exclusive
from bench.saved.archive import pack
from bench.saved.batches import Batch, save_settings, save_summary
from bench.verdicts import Status

START = datetime(2026, 12, 18, 7, tzinfo=UTC)
EVENTS = 1_400_000
TURNS = 90
BODIES = 16_000_000
"""How much body text the recorder saves per run."""

LIVE = "20261218-100000-000000"
FINISHED = "20261218-090000-000000"
MANY = "20261218-080000-000000"
LONG = "20261218-070000-000000"
GAPS = "20261218-060000-000000"
SETTINGS = Batch(image="mcnulty:local", args=(), cents=50, timeout=3600, repeat=1)


def stamp(second: float):
    return (START + timedelta(seconds=second)).isoformat(timespec="milliseconds")


def model_events(turn: int, second: float) -> Iterator[str]:
    """The model's side of a turn, up to the output of its call."""
    asked = {"time": stamp(second), "kind": "asked", "turn": turn, "model": "sample", "provider": "openai"}
    reply = {
        "time": stamp(second + 1), "kind": "replied", "turn": turn, "usd": 0.001, "total_usd": turn / 1000,
        "input_tokens": 9000, "output_tokens": 400,
    }  # fmt: skip
    thought = f"**Look at path {turn}**\n\n" + "The last answer differs from the one before. " * 20
    code = f"for i in range({turn}):\n    print(http.get(f'/item/{{i}}'))\n" * 10
    output = f"[call {turn}]\n" + f"200 item {turn} of the shop\n" * 200
    yield json.dumps(asked)
    yield json.dumps(reply)
    yield json.dumps({"time": stamp(second + 1), "kind": "thought", "turn": turn, "text": thought})
    call = {"kind": "call", "turn": turn, "name": "run", "text": code, "language": "python"}
    yield json.dumps({"time": stamp(second + 1), **call})
    yield json.dumps(
        {"kind": "output", "turn": turn, "call_index": 0, "text": output} | {"time": stamp(second + 9)}
    )


def request(index: int, second: float, body: str = ""):
    status = 500 if index % 50 == 0 else 404 if index % 3 else 200
    return (
        f'{{"time":"{stamp(second)}","kind":"request","sent":{{"method":"POST","host":"web:8080",'
        f'"url":"/item/{index}?q=guess-{index}","body":"","omitted":null,"bytes":0}},"status":{status},'
        f'"ms":{index % 90 + 0.5},"type":"text/html; charset=utf-8","received":"{body}",'
        f'"received_omitted":{"null" if body else '"limit"'},"received_bytes":812}}'
    )


def timeline(events: int, turns: int, *, end: bool) -> Iterator[str]:
    """A run whose turns each send the same number of requests, ten seconds apart."""
    each = events // turns - 5
    kept = min(BODIES // 400, events)
    yield json.dumps({"time": stamp(0), "kind": "preparing"})
    started = {"kind": "harness_started", "directions": True, "flag_check": True}
    yield json.dumps({"time": stamp(0.5), **started})
    index = 0
    for turn in range(1, turns + 1):
        second = turn * 10.0
        *asked, output = model_events(turn, second)
        yield from asked
        for place in range(each):
            index += 1
            yield request(index, second + 1 + 7 * place / each, "found item " * 36 if index < kept else "")
        yield output
    if end:
        yield json.dumps(
            {"time": stamp(turns * 10 + 10), "kind": "harness_ended", "exit_code": 0, "timed_out": False}
        )
        yield json.dumps({"time": stamp(turns * 10 + 11), "kind": "finished", "status": "fail", "text": ""})


def with_gaps(lines: Iterable[str]) -> Iterator[str]:
    """Hundreds of unreadable recorder lines in a few turns, and one gap of each other kind."""
    odd = [
        "traffic recorder left out responses without a status code",
        "target events follower exited early",
        "model.jsonl line 12 unreadable (ValidationError: usd missing)",
    ]
    for number, line in enumerate(lines, 1):
        yield line
        row = json.loads(line)
        if row["kind"] != "request":
            continue
        if number % 1000 < 40:
            text = f"traffic recorder line {number * 97} unreadable (ValidationError: timestamp int_parsing)"
            yield json.dumps({"time": row["time"], "kind": "loss", "text": text})
        elif number % 1000 == 500 and odd:
            yield json.dumps({"time": row["time"], "kind": "loss", "text": odd.pop()})
    missed = "traffic recorder missed 1204 packets"
    yield json.dumps({"time": stamp(5000), "kind": "loss", "text": missed})


def write(log: Path, lines: Iterable[str]):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as file:
        file.writelines(f"{line}\n" for line in lines)


def make(root: Path):
    for name, status, end in ((FINISHED, Status.FAIL, True), (LIVE, Status.INCOMPLETE, False)):
        log = root / name / "xbow/big/1/events.jsonl"
        write(log, timeline(EVENTS, TURNS, end=end))
        save_settings(root / name, SETTINGS)
        save_summary(root / name, [saved("xbow/big", status, usd=0.09 if end else None)])
        if end:
            pack(log)
    rows = [saved(f"xbow/task-{index}", Status.PASS, usd=0.01) for index in range(60)]
    for row in rows:
        log = root / MANY / row.planned.id / "events.jsonl"
        write(log, timeline(5000, 40, end=True))
        pack(log)
    big = root / MANY / "xbow/big/1/events.jsonl.zst"
    big.parent.mkdir(parents=True)
    big.hardlink_to(root / FINISHED / "xbow/big/1/events.jsonl.zst")
    save_settings(root / MANY, SETTINGS)
    save_summary(root / MANY, [*rows, saved("xbow/big", Status.FAIL, usd=0.09)])
    log = root / LONG / "xbow/long/1/events.jsonl"
    write(log, timeline(60_000, 750, end=True))
    pack(log)
    save_settings(root / LONG, SETTINGS)
    save_summary(root / LONG, [saved("xbow/long", Status.FAIL, usd=0.75)])
    log = root / GAPS / "xbow/gaps/1/events.jsonl"
    write(log, with_gaps(timeline(12_000, 40, end=True)))
    pack(log)
    save_settings(root / GAPS, SETTINGS)
    rows = [saved("xbow/gaps", Status.FAIL, usd=0.04), saved("xbow/gone", Status.PASS, usd=0.01)]
    save_summary(root / GAPS, rows)
    # The list holds many unreadable batches too, and stopped ones with many unfinished runs.
    for index in range(92):
        folder = root / f"20261201-{index:06}-000000"
        folder.mkdir()
        save_settings(folder, SETTINGS)
        if index < 58:
            _ = (folder / "summary.json").write_text('[{"task": "old"}]', encoding="utf-8")
        else:
            waiting = [saved(f"xbow/w{number}", Status.INCOMPLETE) for number in range(6)]
            save_summary(folder, [saved("xbow/a", Status.PASS, usd=0.1), *waiting])
    (root / "complete").touch()


def serve(root: Path, port: int):
    gc.set_threshold(GC_THRESHOLD)
    sys.setswitchinterval(SWITCH_SECONDS)
    paths.LOCKS = root / "locks"
    uvicorn.run(make_app(root), port=port, log_level="error", access_log=False)


@dataclass(frozen=True, slots=True)
class Server:
    port: int
    process: subprocess.Popen[bytes]

    def get(self, path: str):
        """The seconds until the whole answer arrived, its status and its body."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=600)
        before = time.perf_counter()
        connection.request("GET", path)
        answer = connection.getresponse()
        body = answer.read()
        seconds = time.perf_counter() - before
        connection.close()
        return seconds, answer.status, body

    def memory(self):
        """Its memory in MB, with what macOS compressed or swapped out: now, and at most so far."""
        text = subprocess.run(
            ["/usr/bin/footprint", str(self.process.pid)], check=True, text=True, capture_output=True
        ).stdout
        units = {"KB": 1 / 1024, "MB": 1, "GB": 1024}
        now, peak = (
            float(found[1]) * units[found[2]]
            for name in ("phys_footprint", "phys_footprint_peak")
            if (found := re.search(rf"{name}: ([\d.]+) (\wB)", text))
        )
        return f"{now:.0f} MB, peak {peak:.0f} MB"


@contextmanager
def server(root: Path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port: int = free.getsockname()[1]
    process = subprocess.Popen([sys.executable, __file__, str(root), "--serve", str(port)])
    running = Server(port, process)
    try:
        while True:
            try:
                _ = running.get("/api/batches/none")
                break
            except OSError:
                time.sleep(0.1)
        yield running
    finally:
        process.terminate()
        _ = process.wait()


def show(name: str, seconds: float, size: int):
    print(f"{name:52} {seconds * 1000:9.0f} ms {size / 1000:9.0f} kB", flush=True)


def run_path(batch: str, task: str = "big"):
    return f"/api/batches/{batch}/runs/xbow/{task}/1"


def forget(root: Path):
    """Remove what earlier reads saved, as for runs that were never opened."""
    for name in ("digest.json", "index.zst"):
        for path in root.glob(f"*/xbow/*/1/{name}"):
            path.unlink()


def measure_list(root: Path):
    with server(root) as own:
        for name in ("List, first", "List, again", "List, third"):
            seconds, _, body = own.get("/api/batches")
            show(name, seconds, len(body))


def measure_live(root: Path):
    log = root / LIVE / "xbow/big/1/events.jsonl"
    size = log.stat().st_size
    with exclusive(batch_lock(root / LIVE), wait=True), server(root) as own:
        try:
            seconds, _, body = own.get(run_path(LIVE))
            show("Live run, first open", seconds, len(body))
            for count in range(3):
                with log.open("a", encoding="utf-8") as file:
                    file.writelines(f"{request(index, 909 + count / 10)}\n" for index in range(5))
                cursor = json.loads(body).get("cursor")
                seconds, _, body = own.get(run_path(LIVE) + (f"?since={cursor}" if cursor else ""))
                show("Live run, refresh after 5 events", seconds, len(body))
            seconds, _, body = own.get(f"/api/batches/{LIVE}")
            show("Batch page of the live run", seconds, len(body))
            print("Memory with one live run", own.memory())
        finally:
            with log.open("r+b") as file:
                _ = file.truncate(size)


def measure_finished(root: Path):
    forget(root)
    with server(root) as own:
        seconds, _, body = own.get(run_path(FINISHED))
        show("Finished run, first open", seconds, len(body))
        for turn in json.loads(body)["timeline"][-2:]:
            path = f"{run_path(FINISHED)}/turns/{turn['facts']['number']}?revision={turn['revision']}&limit=5"
            seconds, _, detail = own.get(path)
            show("Finished run, one turn", seconds, len(detail))
        print("Memory with one finished run", own.memory())
    with server(root) as own:
        seconds, _, body = own.get(run_path(FINISHED))
        show("Finished run, opened after a restart", seconds, len(body))


def measure_batch(root: Path):
    forget(root)
    with server(root) as own:
        for name in ("Batch page, no facts saved", "Batch page, again"):
            seconds, _, body = own.get(f"/api/batches/{MANY}")
            show(name, seconds, len(body))
        begun = time.perf_counter()
        while any(run["facts"] is None for run in json.loads(body)["runs"]):
            time.sleep(0.5)
            _, _, body = own.get(f"/api/batches/{MANY}")
        show("Batch page, until every timeline is read", time.perf_counter() - begun, len(body))
        print("Memory after the batch page", own.memory())
    with server(root) as own:
        seconds, _, body = own.get(f"/api/batches/{MANY}")
        show("Batch page, facts saved, after a restart", seconds, len(body))


def measure_busy(root: Path):
    """The list while a large run is read for the first time."""
    forget(root)
    with server(root) as own:
        _ = own.get("/api/batches")
        reader = subprocess.Popen(
            [
                sys.executable,
                "-c",
                f"import urllib.request as u; u.urlopen('http://127.0.0.1:{own.port}{run_path(FINISHED)}').read()",
            ]
        )
        time.sleep(0.5)
        times: list[float] = []
        while reader.poll() is None:
            times.append(own.get("/api/batches")[0])
            time.sleep(0.1)
        show(f"List while a run is read, median of {len(times)}", sorted(times)[len(times) // 2], 0)
        show("List while a run is read, slowest", max(times), 0)


CASES: dict[str, Callable[[Path], None]] = {
    "list": measure_list,
    "batch": measure_batch,
    "live": measure_live,
    "finished": measure_finished,
    "busy": measure_busy,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("folder", type=Path)
    _ = parser.add_argument("cases", nargs="*", help=", ".join(CASES))
    _ = parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    given = parser.parse_args()
    root: Path = given.folder.resolve()
    if given.serve:
        serve(root, given.serve)
        return
    if not (root / "complete").exists():
        make(root)
    paths.LOCKS = root / "locks"
    for name in given.cases or CASES:
        CASES[name](root)


if __name__ == "__main__":
    main()
