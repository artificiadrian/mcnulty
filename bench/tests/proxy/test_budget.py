"""The spending limit when model calls overlap."""

from collections.abc import Iterator, Sequence
from contextlib import redirect_stdout
from io import StringIO
from itertools import product

import pytest
from mcnulty.providers.base import Api, ProviderName, Tokens

from bench.proxy.budget import Budget
from bench.proxy.records import (
    ModelKey,
    ModelName,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseBody,
)
from bench.proxy.upstream import Success

LIMIT = 50
KEY = ModelKey(provider=ProviderName.OPENAI, api=Api.RESPONSES, path=ProxyPath("/p"), model=ModelName("m"))
USAGE = Tokens(inputs=1, cached=0, written=0, outputs=1)


def admit(budget: Budget, highest: int | None):
    return budget.admit(KEY, RequestBody(model="m"), highest)


def settle(budget: Budget, call: RequestRow, charge: int):
    budget.settle(call, Success(ResponseBody(), USAGE, charge))


def orders(calls: int, started: int = 0, waiting: tuple[int, ...] = ()) -> Iterator[tuple[int, ...]]:
    """Every order in which calls can start and end. A call's number starts it, and again ends it."""
    if started == calls and not waiting:
        yield ()
        return
    if started < calls:
        for rest in orders(calls, started + 1, (*waiting, started)):
            yield (started, *rest)
    for call in waiting:
        for rest in orders(calls, started, tuple(other for other in waiting if other != call)):
            yield (call, *rest)


def check_order(order: Sequence[int], highest: Sequence[int | None], charges: Sequence[int]):
    budget = Budget(LIMIT)
    tried: set[int] = set()
    running: dict[int, RequestRow] = {}
    paid: list[int] = []
    for call in order:
        if call in tried:
            if request := running.pop(call, None):
                settle(budget, request, charges[call])
                paid.append(charges[call])
            continue
        tried.add(call)
        spent = sum(paid)
        most = [highest[other] for other in (*running, call)]
        row = admit(budget, highest[call])
        if isinstance(row, RequestRow):
            assert spent < LIMIT
            if running:
                assert None not in most
                assert spent + sum(cost or 0 for cost in most) <= LIMIT
            running[call] = row
        elif row.code is RefusalCode.BUDGET:
            assert spent >= LIMIT
        else:
            # Only a call that cannot run beside the open ones waits.
            assert row.code is RefusalCode.RESERVED
            assert running
            assert spent < LIMIT
            assert None in most or spent + sum(cost or 0 for cost in most) > LIMIT
    # Without its dearest call the run stays below the limit.
    assert sum(paid) - max(paid) < LIMIT


def test_the_total_passes_the_limit_by_at_most_one_call():
    every_order = tuple(orders(4))
    assert len(every_order) == 105
    with redirect_stdout(StringIO()):
        for highest in product((3, 20, 49, 60, None), repeat=4):
            for order in every_order:
                check_order(order, highest, [70 if cost is None else cost for cost in highest])


def test_cheap_replies_free_what_they_did_not_use():
    with redirect_stdout(StringIO()):
        budget = Budget(LIMIT)
        first, second = admit(budget, 25), admit(budget, 25)
        assert isinstance(first, RequestRow)
        assert isinstance(second, RequestRow)
        assert isinstance(admit(budget, 20), RefusedRow)
        settle(budget, first, 1)
        assert isinstance(admit(budget, 20), RequestRow)


@pytest.mark.parametrize("highest", [LIMIT + 1, None])
def test_a_lone_call_needs_only_money_left(highest: int | None):
    with redirect_stdout(StringIO()):
        budget = Budget(LIMIT)
        for charge in (LIMIT - 1, 60):
            call = admit(budget, highest)
            assert isinstance(call, RequestRow)
            settle(budget, call, charge)
        refused = admit(budget, 1)
    assert isinstance(refused, RefusedRow)
    assert refused.code is RefusalCode.BUDGET
