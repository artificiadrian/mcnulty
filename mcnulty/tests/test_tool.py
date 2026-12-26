"""What the tools accept beyond their schemas."""

import json

import pytest
from pydantic import ValidationError

from mcnulty.tool import Compact, Script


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


@pytest.mark.parametrize(
    ("sent", "keep"),
    [
        ({"keep": ["1", 2]}, [1, 2]),
        ({"keep": 3}, [3]),
        ({"keep": "3"}, [3]),
        ({"keep": None}, []),
        ({}, []),
    ],
)
def test_kept_calls_in_other_forms(sent: dict[str, object], keep: list[int]):
    assert Compact.model_validate_json(json.dumps({"notes": "x"} | sent)).keep == keep


@pytest.mark.parametrize("keep", [["one"], [None], {"a": 1}, True, 1.5])
def test_unclear_kept_calls_are_refused(keep: object):
    with pytest.raises(ValidationError):
        _ = Compact.model_validate_json(json.dumps({"notes": "x", "keep": keep}))
