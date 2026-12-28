"""Whole runs whose context grows long, with simulated replies."""

import json
from pathlib import Path
from typing import cast

import pytest

from mcnulty import agent
from mcnulty.limits import Limits
from mcnulty.model import StopReason
from mcnulty.prompts import FRESH, SEARCH, SHORTENED, notes_request
from mcnulty.providers.openai.client import tool_param
from mcnulty.report import prepare
from mcnulty.tool import COMPACT, Compact, Script
from mcnulty.worker import Execution, session
from tests.responses import (
    CALL,
    CHAT_CALL,
    CHAT_MESSAGE,
    CHAT_TOOL_CALL,
    GPT_OSS,
    MESSAGE,
    MODEL,
    USAGE,
    ChatRequest,
    OpenAIRequest,
    chat,
    chat_client_for,
    client_for,
)

LONG = USAGE | {"input_tokens": 1000}
NOTES = {"notes": "The login works, see call 1.", "keep": [1]}


def call(code: str = "print(42)", *, long: bool = False) -> dict[str, object]:
    turn: dict[str, object] = {"output": [CALL | {"arguments": json.dumps({"code": code, "timeout": None})}]}
    return turn | ({"usage": LONG} if long else {})


def compact(arguments: object = NOTES) -> dict[str, object]:
    return {"output": [CALL | {"name": "compact", "arguments": json.dumps(arguments)}]}


CALLS = [call("def login():\n    return 1"), *[call(f"login() + {n}") for n in range(2, 6)]]
"""Five short calls, so the next long one asks for notes."""
DONE: dict[str, object] = {"output": [MESSAGE]}


def counting():
    number = 0

    def work(request: Script):
        nonlocal number
        number += 1
        return Execution(number, f"output {number} of {len(request.code)}\n", names=f"variables: n{number}")

    return work


def events_of(tmp_path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text("utf-8").splitlines()]


def run(tmp_path: Path, *turns: dict[str, object], limits: Limits | None = None, fresh_starts: int = 0):
    """Returns the outcome, the requests and the trace's events."""
    sent: list[OpenAIRequest] = []
    prepare(tmp_path)
    with client_for(*turns, sent=sent) as respond:
        reason = agent.run(
            respond, MODEL, "find it", tmp_path, limits or Limits(), counting(), 500, fresh_starts
        )
    events = events_of(tmp_path)
    assert len(sent) == len(turns)
    return reason, sent, events


def texts(request: OpenAIRequest):
    return [str(item["content"]) for item in request.input if item["type"] == "message"]


def asks_for_notes(request: OpenAIRequest):
    return request.tool_choice == {"type": "function", "name": "compact"}


def test_a_long_context_starts_over(tmp_path: Path):
    reason, sent, events = run(tmp_path, *CALLS, call("second = 6", long=True), compact(), call(), DONE)
    assert reason is StopReason.COMPLETED
    # The request for notes continues the old conversation and holds the last output.
    asking = sent[6]
    assert asks_for_notes(asking)
    assert asking.previous_response_id == "resp_test"
    output, used, offer, question = asking.input
    assert output["output"] == "[call 6]\noutput 6 of 10\n"
    assert used["content"] == "Used 6 of 200 turns."
    assert offer == {"type": "additional_tools", "role": "developer", "tools": [tool_param(COMPACT)]}
    assert question["content"] == notes_request(fresh=False)
    # The new one starts with the task and refers to nothing earlier.
    fresh = sent[7]
    assert fresh.previous_response_id is None
    assert fresh.tool_choice is None
    task, message = texts(fresh)
    assert task == "find it"
    assert message.startswith(f"{SHORTENED}\n\n{SEARCH}\n\n")
    assert "The login works, see call 1." in message
    assert "The interpreter holds these names, and dir() lists all. variables: n6" in message
    assert "def login():\n    return 1" in message
    assert "output 1 of 25" in message
    assert message.endswith("Used 7 of 200 turns.")
    assert sent[8].previous_response_id == "resp_test"
    assert events[0]["compact_at"] == 500
    assert events[-1]["turn"] == 9
    assert events[-1]["tokens"] == 8 * 110 + 1010


def test_short_runs_send_what_they_always_sent(tmp_path: Path):
    _, sent, _ = run(tmp_path, *CALLS, call(), DONE)
    assert [request.tool_choice for request in sent] == [None] * 7
    assert [item["type"] for item in sent[-1].input] == ["function_call_output", "message"]
    assert list((tmp_path / "workspace").iterdir()) == [tmp_path / "workspace/report.md"]


def test_new_notes_replace_the_old_ones(tmp_path: Path):
    again = compact({"notes": "Only this matters.", "keep": []})
    more = [call(f"later({n})", long=True) for n in range(5)]
    _, sent, _ = run(tmp_path, *CALLS, call(long=True), compact(), *more, again, DONE)
    # Five calls lie between two requests for notes, however long the context is.
    assert [number for number, request in enumerate(sent) if asks_for_notes(request)] == [6, 12]
    _, message = texts(sent[-1])
    assert "Only this matters." in message
    assert "The login works" not in message
    assert "call 1, exit 0, set login: def login(): return 1" in message
    assert "=== " in message
    assert "output 1 of 25" not in message


def rounds(count: int):
    """Six turns each: five long calls, then the notes that the fifth asks for."""
    return [turn for _ in range(count) for turn in (*[call(long=True)] * 5, compact())]


def fresh_start(tmp_path: Path, number: int):
    return FRESH.format(notes=tmp_path / f"workspace/calls/{number:04}.notes.md")


def test_fresh_starts_leave_out_the_notes(tmp_path: Path):
    """With 30 turns and two fresh starts, a new part begins at turns 10 and 20."""
    _, sent, events = run(tmp_path, *rounds(4), DONE, limits=Limits(turns=30), fresh_starts=2)
    asked = [texts(request)[-1] for request in sent if asks_for_notes(request)]
    assert asked == [notes_request(fresh=fresh) for fresh in (False, True, False, True)]
    shortened, first, later, second = (texts(sent[number])[1] for number in (6, 12, 18, 24))
    for message, number in ((first, 10), (second, 20)):
        assert message == "\n\n".join(
            (
                fresh_start(tmp_path, number),
                SEARCH,
                f"The interpreter holds these names, and dir() lists all. variables: n{number}",
                f"Used {number * 6 // 5} of 30 turns.",
            )
        )
        assert (tmp_path / f"workspace/calls/{number:04}.notes.md").read_text("utf-8") == NOTES["notes"]
    assert sent[12].previous_response_id is None
    assert texts(sent[12])[0] == "find it"
    for message in (shortened, later):
        assert message.startswith(SHORTENED)
        assert "The login works" in message
    assert events[0]["fresh_starts"] == 2


def test_no_more_fresh_starts_than_asked_for(tmp_path: Path):
    """A long first stretch skips the first fresh start, and the end of the run adds none."""
    turns = (*[call()] * 20, call(long=True), compact(), *rounds(1), DONE)
    _, sent, _ = run(tmp_path, *turns, limits=Limits(turns=30), fresh_starts=2)
    asked = [texts(request)[-1] for request in sent if asks_for_notes(request)]
    assert asked == [notes_request(fresh=True), notes_request(fresh=False)]


def test_notes_after_a_boundary_leave_the_next_fresh_start(tmp_path: Path):
    """The notes are asked for in the last turn of a part and arrive in the first of the next."""
    turns = (*[call()] * 18, call(long=True), compact(), *rounds(1), DONE)
    _, sent, _ = run(tmp_path, *turns, limits=Limits(turns=30), fresh_starts=2)
    asked = [texts(request)[-1] for request in sent if asks_for_notes(request)]
    assert asked == [notes_request(fresh=True)] * 2


def test_a_failed_fresh_start_comes_with_the_next_notes(tmp_path: Path):
    turns = (*[call(long=True)] * 5, DONE, DONE, *rounds(1), DONE)
    _, sent, _ = run(tmp_path, *turns, limits=Limits(turns=15), fresh_starts=2)
    asked = [request for request in sent if asks_for_notes(request)]
    assert len(asked) == 3
    assert notes_request(fresh=True) in texts(asked[0])
    assert texts(asked[2])[-1] == notes_request(fresh=True)
    assert texts(sent[-1])[1].startswith(fresh_start(tmp_path, 10))


def test_lost_notes_stay_in_the_conversation(tmp_path: Path):
    prepare(tmp_path)
    taken = tmp_path / "workspace/calls/0005.notes.md"
    taken.mkdir(parents=True)
    sent: list[OpenAIRequest] = []
    with client_for(*rounds(1), DONE, sent=sent) as respond:
        assert agent.run(respond, MODEL, "find it", tmp_path, Limits(turns=10), counting(), 500, 1)
    assert texts(sent[-1])[1].startswith(SHORTENED)
    assert "The login works" in texts(sent[-1])[1]


BAD = [
    pytest.param(compact({"notes": " ", "keep": []}), "the notes are empty", id="empty"),
    pytest.param(
        compact({"notes": "x", "keep": ["one"]}), "keep.0: Input should be a valid integer", id="keep"
    ),
    pytest.param(call(), "Your reply called 'run' instead of compact. Nothing ran.", id="other-tool"),
    pytest.param(DONE, "Your reply did not call compact.", id="text"),
    pytest.param(
        DONE | {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
        "Your reply was cut off at the output limit.",
        id="cut",
    ),
]


@pytest.mark.parametrize(("bad", "problem"), BAD)
def test_bad_notes_are_asked_for_once_more(tmp_path: Path, bad: dict[str, object], problem: str):
    reason, sent, events = run(tmp_path, *CALLS, call(long=True), bad, compact(), DONE)
    assert reason is StopReason.COMPLETED
    assert asks_for_notes(sent[7])
    assert problem in texts(sent[7])[-1]
    assert texts(sent[8])[1].startswith(SHORTENED)
    [message] = [event["message"] for event in events if event["event"] == "rejected"]
    assert problem in str(message)


@pytest.mark.parametrize(("bad", "problem"), BAD)
def test_failed_notes_lose_nothing(tmp_path: Path, bad: dict[str, object], problem: str):
    """The run goes on with its whole conversation and asks again after five more calls. The failures do not
    add up to the malformed replies that end a run."""
    later = [call(long=True) for _ in range(5)]
    turns = (*CALLS, call(long=True), bad, bad, *later, bad, compact(), DONE)
    reason, sent, _ = run(tmp_path, *turns)
    assert reason is StopReason.COMPLETED
    whole = sent[8]
    assert not asks_for_notes(whole)
    assert whole.previous_response_id == "resp_test"
    assert [item["type"] for item in whole.input] == ["function_call_output", "message"]
    assert problem not in str(whole.input)
    assert [number for number, request in enumerate(sent) if asks_for_notes(request)] == [6, 7, 13, 14]


def test_no_notes_without_a_turn_to_use_them(tmp_path: Path):
    reason, sent, _ = run(tmp_path, *CALLS, call(long=True), call(), limits=Limits(turns=7))
    assert reason is StopReason.TURN_LIMIT
    assert not any(map(asks_for_notes, sent))


def test_a_spent_limit_ends_the_run_during_the_notes(tmp_path: Path):
    prepare(tmp_path)
    _ = (tmp_path / "workspace/report.md").write_text("draft", "utf-8")
    refused = StopReason.COST_LIMIT
    with client_for(*CALLS, call(long=True)) as respond:
        reason = agent.run(
            lambda request: refused if request.offered else respond(request),
            MODEL, "find it", tmp_path, Limits(), counting(), 500,
        )  # fmt: skip
    assert reason is refused
    assert (tmp_path / "workspace/report.md").read_text("utf-8") == "draft"


def test_output_cannot_imitate_a_marker(tmp_path: Path):
    _, sent, _ = run(tmp_path, *CALLS, call(long=True), compact(), DONE)
    _, message = texts(sent[-1])
    marks = {line.split()[1] for line in message.splitlines() if line.startswith("=== ")}
    assert len(marks) == 1
    assert len(marks.pop()) == 8
    (tmp_path / "again").mkdir()
    _, sent, _ = run(tmp_path / "again", *CALLS, call(long=True), compact(), DONE)
    assert texts(sent[-1])[1] != message


def test_deepinfra_gets_the_tool_beside_run(tmp_path: Path):
    def turn(name: str, arguments: object, tokens: int = 100):
        function = {"name": name, "arguments": json.dumps(arguments)}
        usage = {"prompt_tokens": tokens, "completion_tokens": 10}
        return chat(CHAT_CALL | {"tool_calls": [CHAT_TOOL_CALL | {"function": function}]}, usage=usage)

    script = {"code": "print(1)", "timeout": None}
    sent: list[ChatRequest] = []
    turns = (
        *[turn("run", script)] * 4,
        turn("run", script, 1000),
        turn("compact", NOTES),
        chat(CHAT_MESSAGE),
    )
    prepare(tmp_path)
    with chat_client_for(*turns, sent=sent) as respond:
        assert agent.run(respond, GPT_OSS, "find it", tmp_path, Limits(), counting(), 500) == "completed"
    assert [len(request.tools) for request in sent] == [1] * 5 + [2, 1]
    assert sent[5].messages[-1] == {"role": "user", "content": notes_request(fresh=False)}
    assert [message["role"] for message in sent[6].messages] == ["system", "user", "user"]


def test_the_interpreter_survives(tmp_path: Path):
    """With the real interpreter: names stay, and each call's code can be read from its file."""
    prepare(tmp_path)
    codes = ["def login():\n    return 'token'", *["pass"] * 4]
    check = "print(login(), open('calls/0001.py').read())"
    turns = (*map(call, codes), call("pass", long=True), compact(), call(check), DONE)
    sent: list[OpenAIRequest] = []
    with client_for(*turns, sent=sent) as respond, session(tmp_path / "workspace") as work:
        assert agent.run(respond, MODEL, "find it", tmp_path, Limits(), work, 500) == "completed"
    assert "dir() lists all. functions: login()" in texts(sent[7])[1]
    assert sent[8].input[0]["output"] == f"[call 7]\ntoken {codes[0]}\n"


def test_the_model_searches_what_it_no_longer_sees(tmp_path: Path):
    """With the real interpreter, in another folder and after the model used the module's name."""
    prepare(tmp_path)
    thought = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "Try the login."}],
    }
    middle = "print('a' * 9000 + ' needle ' + 'b' * 9000)"
    first = call(middle)
    first["output"] = [thought, *cast("list[object]", first["output"])]
    turns = (
        first,
        call("history = 1; import os; os.chdir('/')"),
        *[call()] * 2,
        call(long=True),
        compact({"notes": "First notes.", "keep": []}),
        call("import history; history.find('needle|Try|First')"),
        *[call()] * 3,
        call(long=True),
        compact({"notes": "Second notes.", "keep": []}),
        call("history.notes()"),
        call("history.call(1)"),
        DONE,
    )
    sent: list[OpenAIRequest] = []
    with client_for(*turns, sent=sent) as respond, session(tmp_path / "workspace") as work:
        assert agent.run(respond, MODEL, "find it", tmp_path, Limits(), work, 500) == "completed"
    outputs = [str(request.input[0].get("output")) for request in sent]
    assert outputs[7].splitlines()[1:5] == [
        "call 1 reasoning: Try the login.",
        "call 1 code: print('a' * 9000 + ' needle ' + 'b' * 9000)",
        f"call 1 output: {'a' * 39} needle {'b' * 73}",
        "call 5 notes: First notes.",
    ]
    assert SEARCH in texts(sent[12])[1]
    notes = "--- notes after call 5\nFirst notes.\n--- notes after call 10\nSecond notes."
    assert outputs[13].startswith(f"[call 11]\n{notes}\n")
    assert outputs[14].startswith(
        f"[call 12]\n--- call 1, exit 0\n--- reasoning\nTry the login.\n--- code\n{middle}"
    )
    assert "bytes cut" in outputs[14]


def test_deepinfra_reasoning_is_saved(tmp_path: Path):
    usage = {"prompt_tokens": 1000, "completion_tokens": 10}
    function = {"name": "compact", "arguments": json.dumps(NOTES)}
    notes = CHAT_CALL | {"tool_calls": [CHAT_TOOL_CALL | {"function": function}]}
    turns = (*[chat(CHAT_CALL, usage=usage)] * 5, chat(notes), chat(CHAT_MESSAGE))
    prepare(tmp_path)
    with chat_client_for(*turns) as respond:
        assert agent.run(respond, GPT_OSS, "find it", tmp_path, Limits(), counting(), 500) == "completed"
    saved = (tmp_path / "workspace/calls/0005.json").read_text("utf-8")
    assert saved == '{"exit": 0, "reasoning": "Multiply.", "whole": true}'


def test_the_models_own_history_file_stays(tmp_path: Path):
    prepare(tmp_path)
    own = tmp_path / "workspace/history.py"
    _ = own.write_text("mine = 1\n", "utf-8")
    sent: list[OpenAIRequest] = []
    with client_for(*CALLS, call(long=True), compact(), DONE, sent=sent) as respond:
        assert agent.run(respond, MODEL, "find it", tmp_path, Limits(), counting(), 500) == "completed"
    assert own.read_text("utf-8") == "mine = 1\n"
    assert SEARCH not in texts(sent[-1])[1]


def test_the_tool_holds_no_unsupported_schema():
    schema = Compact.model_json_schema()
    assert schema["required"] == ["notes", "keep"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["keep"]["items"] == {"type": "integer"}
