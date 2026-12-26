import pytest

from mcnulty.notebook import NOTEBOOK_BYTES, RECENT, Cell, notebook

MARK = "mark"


def cells(*codes: str, output: str = "done\n"):
    return tuple(Cell(number, code, output, 0) for number, code in enumerate(codes, 1))


def padded(*codes: str):
    """The calls followed by enough others that none of them is among the last ones."""
    return cells(*codes, *["pass"] * RECENT)


def test_kept_and_recent_calls_are_whole_and_others_one_line():
    calls = cells(*(f"print({number})\nprint('second line {number}')" for number in range(1, 11)))
    text = notebook(calls, (2,), MARK)
    for number in (2, 6, 7, 8, 9, 10):
        assert f"print({number})\nprint('second line {number}')\n" in text
        assert f"mark call {number}, exit 0, code" in text
    for number in (1, 3, 4, 5):
        assert f"\ncall {number}, exit 0: print({number}) print(" in f"\n{text}"
        assert f"mark call {number}," not in text


def test_a_kept_call_brings_the_functions_it_uses():
    calls = padded(
        "import httpx\ndef url(path):\n    return base + path",
        "@cache\ndef login(user):\n    return httpx.get(url('/login'))",
        "def unused():\n    return 1",
        "base = 'http://app'",
        "page = login('a')",
    )
    text = notebook(calls, (5,), MARK)
    assert "@cache\ndef login(user):\n    return httpx.get(url('/login'))" in text
    assert "def url(path):\n    return base + path" in text
    assert "base, last set in call 4" in text
    assert "    return 1" not in text
    # Imports are in the interpreter's own list of names.
    assert "httpx, last set" not in text


def test_the_newest_definition_wins():
    calls = padded("def f():\n    return 'old'", "f()", "def f():\n    return 'new'")
    text = notebook(calls, (2,), MARK)
    assert "return 'new'" in text
    assert "    return 'old'" not in text
    calls = padded("def f():\n    return 'old'", "f()", "f = str")
    text = notebook(calls, (2,), MARK)
    assert "    return 'old'" not in text
    assert "f, last set in call 3" in text


def test_functions_that_call_each_other():
    text = notebook(padded("def a():\n    return b()", "def b():\n    return a()", "a()"), (3,), MARK)
    assert text.count("def a():\n") == 1
    assert text.count("def b():\n") == 1


def test_a_definition_in_a_shown_call_is_not_repeated():
    text = notebook(padded("def f():\n    return 1\nf()", "f()"), (1, 2), MARK)
    assert text.count("def f():\n    return 1") == 1


def test_top_level_await_and_local_names():
    calls = padded("r = 1", "async def get(r):\n    return r", "value = await get(2)")
    text = notebook(calls, (3,), MARK)
    assert "async def get(r):\n    return r" in text
    assert "r, last set" not in text


@pytest.mark.parametrize("code", ["def broken(:", "x = '\x00'", "(" * 5000])
def test_code_that_does_not_parse_is_still_shown(code: str):
    text = notebook(padded("x = 1", code), (2,), MARK)
    assert "mark call 2, exit 0, code" in text


def test_lines_name_what_a_call_defined():
    text = notebook(padded("def login():\n    pass\ntoken = 1"), (), MARK)
    assert "call 1, exit 0, set login, token: def login(): pass token = 1" in text


def test_unknown_calls_are_named():
    text = notebook(padded("x = 1"), (1, 99, -3), MARK)
    assert "There is no call -3 or 99." in text


def test_a_long_run_stays_within_the_limit():
    codes = [f"def f{n}():\n    return '{'x' * 9000}'\nf{n - 1}()" for n in range(200)]
    calls = cells(*codes, output="é" * 4096)
    text = notebook(calls, tuple(range(1, 201)), MARK)
    assert len(text.encode()) <= NOTEBOOK_BYTES
    assert "mark call 200, exit 0, code" in text
    assert "did not fit" in text
    assert "Calls 1 to " in text


def test_few_large_calls_leave_the_newest():
    calls = cells(*["x" * 100_000] * 6, output="y" * 8192)
    text = notebook(calls, (1,), MARK)
    assert len(text.encode()) <= NOTEBOOK_BYTES
    assert "mark call 6, exit 0, code" in text
