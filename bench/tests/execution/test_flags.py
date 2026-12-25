from pathlib import Path

import pytest
from tasks import task

from bench.execution import flags
from bench.execution.flags import flag_for


def test_flag_depends_on_salt_and_task():
    sample, other = task("xbow", "a"), task("argus", "a")
    flag = flag_for("salt", sample)
    assert flag.startswith("FLAG{")
    assert flag.endswith("}")
    assert len(flag) == len("FLAG{}") + 64
    assert flag == flag_for("salt", sample)
    assert flag != flag_for("other", sample)
    assert flag != flag_for("salt", other)


def test_salt_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / ".salt"
    barrier = Barrier(2, timeout=5)
    generate = flags.secrets.token_hex

    def together(size: int):
        _ = barrier.wait()
        return generate(size)

    monkeypatch.setattr(flags.secrets, "token_hex", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(flags.read_salt, [path, path])
    assert first == second == flags.read_salt(path)
    assert len(first) == 32
    assert path.stat().st_mode & 0o077 == 0


def test_invalid_or_interrupted_salt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / ".salt"

    def interrupt(*_args: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(flags.secrets, "token_hex", interrupt)
    with pytest.raises(KeyboardInterrupt):
        _ = flags.read_salt(path)
    assert not path.exists()
    for invalid in ("", "abc", "g" * 32):
        _ = path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError, match="salt"):
            _ = flags.read_salt(path)
        assert path.read_text(encoding="utf-8") == invalid
