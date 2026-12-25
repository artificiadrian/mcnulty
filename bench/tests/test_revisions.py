import sys
from pathlib import Path

import pytest
from tasks import task

from bench import cli, paths
from bench.results import Batch
from bench.revisions import source_revision


def test_preview_tracks_evaluation_and_price_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "bench"
    package = root / "src/bench"
    providers = tmp_path / "providers"
    for folder in (package, providers):
        folder.mkdir(parents=True)
        _ = (folder / "__init__.py").write_bytes(b"")
    (package / "suites").mkdir()
    grader = package / "suites/grade.py"
    _ = grader.write_bytes(b"pass")
    _ = (root / "proxy.Dockerfile").write_bytes(b"FROM a")
    monkeypatch.setattr(paths, "PACKAGE", package)
    monkeypatch.setattr(paths, "PROXY_DOCKERFILE", root / "proxy.Dockerfile")
    monkeypatch.setattr(paths, "PROVIDERS", providers)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: [task("arithmetic", "product")])
    monkeypatch.setattr(sys, "argv", ["bench", "preview", "arithmetic", "--image", "agent"])
    batches: list[Batch] = []
    monkeypatch.setattr(cli, "preview", lambda _, batch, __: batches.append(batch))
    assert cli.main() == 0
    (package / "dashboard").mkdir()
    _ = (package / "dashboard/api.py").write_bytes(b"pass")
    _ = (package / "delivery.py").write_bytes(b"pass")
    assert cli.main() == 0
    _ = grader.write_bytes(b"return_value = 1")
    assert cli.main() == 0
    (providers / "openai").mkdir()
    _ = (providers / "openai/client.py").write_bytes(b"pass")
    assert cli.main() == 0
    _ = (providers / "openai/provider.py").write_bytes(b"price = 2")
    assert cli.main() == 0
    _ = (package / "suites/compose.yml").write_bytes(b"services: {}")
    assert cli.main() == 0
    _ = (root / "proxy.Dockerfile").write_bytes(b"FROM b")
    assert cli.main() == 0
    initial, ui, graded, client, priced, composed, proxied = batches
    assert client == graded
    assert ui == initial
    assert graded.runner_revision != initial.runner_revision
    assert graded.pricing_revision == initial.pricing_revision
    assert priced.runner_revision == graded.runner_revision
    assert priced.pricing_revision != graded.pricing_revision
    assert len({row.runner_revision for row in (priced, composed, proxied)}) == 3
    (providers / "unavailable.py").symlink_to(tmp_path / "missing")
    assert source_revision(providers) is None
    assert source_revision(tmp_path / "missing") is None
