import json
from io import StringIO

import pytest

from bench.proxy.ledger import ledger


def test_proxy_accounting_requires_complete_matching_pairs():
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(id=1, key=key, time="2026-01-01T00:00:00Z")
    request = json.dumps(dict(fields, event="request", request={"model": "m"}))
    response = dict(fields, event="response", response="error", status=502, usage=None, cost=0, spent=0)
    reply = json.dumps(response)
    assert ledger([]).usd == 0
    assert ledger([request, reply]).usd == 0
    for reason, rows in (
        ("missing response", [request]),
        ("unmatched model response", [reply]),
        ("unmatched model response", [request, json.dumps(dict(response, id=2))]),
        ("expected model request", [request, request, reply]),
        ("unmatched model response", [request, reply, reply]),
        (
            "unmatched model response",
            [request, json.dumps(dict(response, key=dict(key, provider="deepinfra")))],
        ),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, api="chat")))]),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, path="/other")))]),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, model="other")))]),
        ("spending disagrees", [request, json.dumps(dict(response, spent=1))]),
    ):
        with pytest.raises(ValueError, match=reason):
            _ = ledger(rows)


def test_ledger_matches_out_of_order_replies():
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(key=key, time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m"})
    usage = dict(inputs=1, cached=0, written=0, outputs=1)
    reply = dict(fields, event="response", response={}, status=200, usage=usage, cost=7)
    requests = [json.dumps(dict(request, id=i)) for i in (1, 2)]
    with pytest.raises(ValueError, match="missing response for model request 1"):
        _ = ledger(requests)
    replies = [json.dumps(dict(reply, id=2, spent=7)), json.dumps(dict(reply, id=1, spent=14))]
    assert ledger(requests + replies).usd == 14e-9


def test_ledger_memory_is_independent_of_missed_body_count():
    import tracemalloc

    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(key=key, time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m", "text": "a" * 32768})
    reply = dict(fields, event="response", response="error", status=502, usage=None, cost=0, spent=0)
    lines = (json.dumps(dict(row, id=i)) for i in range(1, 257) for row in (request, reply))
    tracemalloc.start()
    try:
        assert ledger(lines).rows == 512
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 1024**2


def test_unicode_in_proxy_records():
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(id=1, key=key, time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m", "text": "a\u2028b"})
    usage = dict(inputs=1, cached=0, written=0, outputs=1)
    reply = dict(
        fields, event="response", response={"text": "c\u2029d"}, status=200, usage=usage, cost=7, spent=7
    )
    log = "\n".join(json.dumps(row, ensure_ascii=False) for row in (request, reply))
    assert ledger(StringIO(log)).usd == 7e-9
