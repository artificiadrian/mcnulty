from pathlib import Path

from bench.revisions import code_revisions


def test_revisions_track_evaluation_and_price_sources(tmp_path: Path):
    package, providers, dockerfile = (tmp_path / name for name in ("bench", "providers", "proxy.Dockerfile"))

    def after(path: Path, text: str):
        path.parent.mkdir(exist_ok=True)
        _ = path.write_text(text, encoding="utf-8")
        return code_revisions(package, dockerfile, providers)

    for path in (package / "__init__.py", providers / "__init__.py", dockerfile):
        path.parent.mkdir(exist_ok=True)
        path.touch()
    initial = after(package / "suites/grade.py", "pass")
    assert after(package / "dashboard/api.py", "pass") == initial
    assert after(package / "analysis/scores.py", "pass") == initial
    graded = after(package / "suites/grade.py", "return_value = 1")
    assert graded.runner != initial.runner
    assert graded.pricing == initial.pricing
    assert after(providers / "openai/client.py", "pass") == graded
    priced = after(providers / "openai/provider.py", "price = 2")
    assert priced.runner == graded.runner
    assert priced.pricing != graded.pricing
    composed = after(package / "suites/compose.yml", "services: {}")
    proxied = after(dockerfile, "FROM b")
    assert len({revisions.runner for revisions in (priced, composed, proxied)}) == 3
