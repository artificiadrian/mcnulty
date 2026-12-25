"""Checks the proxy's saved log: every call has its reply, and the charges add up."""

from collections.abc import Iterable
from dataclasses import dataclass

from mcnulty.providers.base import in_usd

from bench.proxy.records import ROW, ModelKey, RequestRow, ResponseRow


@dataclass(frozen=True, slots=True)
class Ledger:
    rows: int
    usd: float | None
    lost_usd: float


def ledger(lines: Iterable[str]):
    """Validate all charges without retaining the request or response bodies."""
    total = 0
    lost = 0
    uncertain = False
    expected = 1
    pending: dict[int, ModelKey] = {}
    rows = 0
    for line in lines:
        rows += 1
        row = ROW.validate_json(line)
        if isinstance(row, RequestRow):
            if row.id != expected:
                message = f"expected model request {expected}, got {row.id}"
                raise ValueError(message)
            pending[row.id] = row.key
            expected += 1
            continue
        if isinstance(row, ResponseRow):
            if pending.pop(row.id, None) != row.key:
                message = f"unmatched model response {row.id}"
                raise ValueError(message)
            if row.cost is None:
                uncertain = True
            else:
                total += row.cost
                lost += row.cost if row.lost else 0
        if row.spent != total:
            message = "proxy spending disagrees with recorded charges"
            raise ValueError(message)
    if pending:
        message = f"missing response for model request {next(iter(pending))}"
        raise ValueError(message)
    if uncertain:
        return Ledger(rows, None, 0)
    return Ledger(rows, in_usd(total), in_usd(lost))
