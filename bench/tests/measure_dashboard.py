"""Measure the dashboard's server on made-up runs of the largest size. Not a test, so pytest leaves it alone.

    uv run python tests/measure_dashboard.py FOLDER [CASE ...]

FOLDER receives the runs, about 300 MB, and keeps them for the next time. Each case starts a server of its own
and stops it afterwards.
"""

import argparse
import gc
import http.client
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import final

import uvicorn
from saved import saved

from bench import paths
from bench.capture import events
from bench.capture.layout import FINISHED as TIMELINE
from bench.capture.timeline import Timeline
from bench.dashboard.api import GC_THRESHOLD, SWITCH_SECONDS, make_app
from bench.locks import batch_lock, exclusive
from bench.saved.batches import Batch, save_settings, save_summary
from bench.verdicts import Status

START = datetime(2026, 12, 18, 7, tzinfo=UTC)
REQUESTS = 1_400_000
TURNS = 90
BODIES = 16_000_000
"""How much body text the recorder saves per run."""

LIVE = "20261218-100000-000000"
FINISHED = "20261218-090000-000000"
MANY = "20261218-080000-000000"
LONG = "20261218-070000-000000"
GAPS = "20261218-060000-000000"
SETTINGS = Batch(image="mcnulty:local", args=(), cents=50, timeout=3600, repeat=1)


def moment(second: float):
    return START + timedelta(seconds=second)


def body(text: str, *, saved: bool = True):
    return events.Body(text=text, omitted=None if saved else events.Omission.LIMIT, bytes=len(text) or 812)


@final
class Run:
    """A made-up run whose turns each send the same number of requests, ten seconds apart."""

    def __init__(self, folder: Path, requests: int, turns: int, *, gaps: bool = False):
        folder.mkdir(parents=True, exist_ok=True)
        self.timeline = Timeline(folder)
        self.requests = requests
        self.turns = turns
        self.gaps = gaps
        self.index = 0
        self.groups: dict[int, int] = {}

    def write(self):
        add = self.timeline.add
        _ = add(events.Preparing(time=moment(0)))
        _ = add(events.HarnessStarted(time=moment(0.5), directions=True, flag_check=True))
        each = self.requests // self.turns
        for turn in range(1, self.turns + 1):
            second = turn * 10.0
            self.ask(turn, second)
            for place in range(each):
                self.request(second + 1 + 7 * place / each)
                if self.gaps and self.index % 1000 < 40:
                    kind = events.GapKind.REQUESTS
                    text = f"traffic recorder line {self.index * 97} unreadable (ValidationError)"
                    _ = add(events.Gap(time=moment(second + 1 + 7 * place / each), kind=kind, detail=text))
            text = f"[call {turn}]\n" + f"200 item {turn} of the shop\n" * 200
            _ = add(events.Output(time=moment(second + 9), turn=turn, call_index=0, text=text))

    def ask(self, turn: int, second: float):
        """The model's side of a turn, up to its call."""
        add = self.timeline.add
        self.groups = {}
        _ = add(events.Asked(time=moment(second), turn=turn, model="sample", provider="openai"))
        after = moment(second + 1)
        _ = add(
            events.Replied(
                time=after, turn=turn, usd=0.001, total_usd=turn / 1000, input_tokens=9000, output_tokens=400
            )
        )
        thought = f"**Look at path {turn}**\n\n" + "The last answer differs from the one before. " * 20
        _ = add(events.Thought(time=after, turn=turn, text=thought))
        code = f"for i in range({turn}):\n    print(http.get(f'/item/{{i}}'))\n" * 10
        _ = add(events.Call(time=after, turn=turn, name="run", text=code, language=events.Language.PYTHON))

    def request(self, second: float):
        self.index += 1
        index = self.index
        status = 500 if index % 50 == 0 else 404 if index % 3 else 200
        kind = "text/html; charset=utf-8"
        if status not in self.groups:
            self.groups[status] = self.timeline.add(
                events.ExchangeGroup(
                    method="POST", host="web:8080", path="/item/#", status=status, type=kind, alike=True
                )
            )
        kept = index < min(BODIES // 400, self.requests)
        _ = self.timeline.add(
            events.Request(
                time=moment(second),
                group=self.groups[status],
                url=f"/item/{index}?q=guess-{index}",
                ms=index % 90 + 0.5,
                sent=body(""),
                received=body("found item " * 36 if kept else "", saved=kept),
            )
        )

    def end(self):
        second = self.turns * 10
        add = self.timeline.add
        _ = add(events.HarnessEnded(time=moment(second + 10), exit_code=0, timed_out=False))
        _ = add(events.Finished(time=moment(second + 11), status=Status.FAIL, text=""))
        self.timeline.finish()


def write(folder: Path, requests: int, turns: int, *, gaps: bool = False):
    run = Run(folder, requests, turns, gaps=gaps)
    run.write()
    run.end()


def attempt(batch: Path, task: str = "big"):
    return batch / "xbow" / task / "1"


def make(root: Path):
    write(attempt(root / FINISHED), REQUESTS, TURNS)
    save_settings(root / FINISHED, SETTINGS)
    save_summary(root / FINISHED, [saved("xbow/big", Status.FAIL, usd=0.09)])
    rows = [saved(f"xbow/task-{index}", Status.PASS, usd=0.01) for index in range(60)]
    for row in rows:
        write(root / MANY / row.planned.id, 5000, 40)
    big = attempt(root / MANY)
    big.mkdir(parents=True)
    (big / TIMELINE).hardlink_to(attempt(root / FINISHED) / TIMELINE)
    save_settings(root / MANY, SETTINGS)
    save_summary(root / MANY, [*rows, saved("xbow/big", Status.FAIL, usd=0.09)])
    write(attempt(root / LONG, "long"), 60_000, 750)
    save_settings(root / LONG, SETTINGS)
    save_summary(root / LONG, [saved("xbow/long", Status.FAIL, usd=0.75)])
    write(attempt(root / GAPS, "gaps"), 12_000, 40, gaps=True)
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
    for name in ("digest.json",):
        for path in root.glob(f"*/xbow/*/1/{name}"):
            path.unlink()


def measure_list(root: Path):
    with server(root) as own:
        for name in ("List, first", "List, again", "List, third"):
            seconds, _, body = own.get("/api/batches")
            show(name, seconds, len(body))


def measure_live(root: Path):
    folder = attempt(root / LIVE)
    shutil.rmtree(root / LIVE, ignore_errors=True)
    run = Run(folder, REQUESTS, TURNS)
    save_settings(root / LIVE, SETTINGS)
    save_summary(root / LIVE, [saved("xbow/big", Status.INCOMPLETE)])
    begun = time.perf_counter()
    run.write()
    seconds = time.perf_counter() - begun
    print(f"Written with {REQUESTS / seconds:.0f} requests/s")
    with exclusive(batch_lock(root / LIVE), wait=True), server(root) as own:
        seconds, _, answer = own.get(run_path(LIVE))
        show("Live run, first open", seconds, len(answer))
        for count in range(5):
            for _ in range(5):
                run.request(909 + count / 10)
            version = json.loads(answer)["version"]
            seconds, _, answer = own.get(f"{run_path(LIVE)}?since={version}")
            show("Live run, refresh after 5 events", seconds, len(answer))
        seconds, _, answer = own.get(f"/api/batches/{LIVE}")
        show("Batch page of the live run", seconds, len(answer))
        print("Memory with one live run", own.memory())
    begun = time.perf_counter()
    run.end()
    show("Finishing the file", time.perf_counter() - begun, (folder / TIMELINE).stat().st_size)
    shutil.rmtree(root / LIVE)


def measure_finished(root: Path):
    forget(root)
    with server(root) as own:
        seconds, _, body = own.get(run_path(FINISHED))
        show("Finished run, first open", seconds, len(body))
        for turn in json.loads(body)["timeline"][-2:]:
            path = f"{run_path(FINISHED)}/turns/{turn['facts']['number']}"
            revision = f"revision={turn['revision']}"
            seconds, _, detail = own.get(f"{path}?{revision}&limit=5")
            show("Finished run, one turn", seconds, len(detail))
            seconds, _, detail = own.get(f"{path}/groups?{revision}")
            show("Finished run, groups of a turn", seconds, len(detail))
            group = json.loads(detail)["requests"][0]["id"]
            seconds, _, detail = own.get(f"{path}/groups/{group}?{revision}")
            show("Finished run, requests of a group", seconds, len(detail))
        for text in ("guess-77777", "nowhere", "item"):
            seconds, _, detail = own.get(f"{run_path(FINISHED)}/search?text={text}")
            show(f"Finished run, search for {text}", seconds, len(detail))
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
