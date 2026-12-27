"""What the tools accept beyond their schemas."""

import json

import pytest
from pydantic import ValidationError

from mcnulty.model import describe
from mcnulty.tool import CALL_SECONDS, Compact, Script


@pytest.mark.parametrize(
    ("sent", "timeout"),
    [
        ({"timeout": 30}, 30),
        ({"timeout": "30"}, 30),
        ({"timeout": 30.0}, 30),
        ({"timeout": 0.5}, 1),
        ({"timeout": None}, None),
        ({}, None),
    ],
)
def test_a_timeout_in_other_forms(sent: dict[str, object], timeout: int | None):
    assert Script.model_validate_json(json.dumps({"code": "x"} | sent)).timeout == timeout


@pytest.mark.parametrize(
    "sent", [{"timeout": "soon"}, {"timeout": True}, {"timeout": [30]}, {"cwd": "/"}, {"code": ["x"]}]
)
def test_an_unclear_script_is_refused(sent: dict[str, object]):
    with pytest.raises(ValidationError):
        _ = Script.model_validate_json(json.dumps({"code": "x"} | sent))


@pytest.mark.parametrize(("sent", "seconds"), [(None, CALL_SECONDS), (0, 1), (-5, 1), (30, 30)])
def test_only_a_missing_timeout_means_the_default(sent: int | None, seconds: int):
    assert Script(code="x", timeout=sent).seconds == seconds


@pytest.mark.parametrize(
    ("sent", "keep"),
    [
        ({"keep": ["1", 2]}, [1, 2]),
        ({"keep": 3}, [3]),
        ({"keep": "3"}, [3]),
        ({"keep": [3.0, [1, ["2"]], []]}, [3, 1, 2]),
        ({"keep": None}, []),
        ({}, []),
    ],
)
def test_kept_calls_in_other_forms(sent: dict[str, object], keep: list[int]):
    assert Compact.model_validate_json(json.dumps({"notes": "x"} | sent)).keep == keep


@pytest.mark.parametrize("keep", [["one"], [None], [[None]], {"a": 1}, True, 1.5, [1.5]])
def test_unclear_kept_calls_are_refused(keep: object):
    with pytest.raises(ValidationError):
        _ = Compact.model_validate_json(json.dumps({"notes": "x", "keep": keep}))


def test_a_correction_counts_the_problems_it_leaves_out():
    sent: dict[str, object] = {"timeout": "soon", "cwd": "/", "env": {}, "shell": True}
    with pytest.raises(ValidationError) as caught:
        _ = Script.model_validate_json(json.dumps(sent))
    assert describe(caught.value).endswith("; and 2 more")
