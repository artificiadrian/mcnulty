"""The run's budget, and the log of every request and reply that it decides on."""

from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Lock
from typing import final

from pydantic import JsonValue

from bench.proxy.records import (
    LogEvent,
    ModelKey,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseRow,
    Row,
    error_body,
)
from bench.proxy.requests import Refusal
from bench.proxy.upstream import Lost, NotSent, Rejection, Reply, Success, UnknownCharge

LOG_WAIT_SECONDS = 1


def log(row: Row):
    # Escape Unicode line separators so a single provider string cannot split a record.
    print(row.model_dump_json(exclude_unset=True, ensure_ascii=True), flush=True)


@final
class LogUnavailable(Exception):
    """The proxy cannot safely forward another request."""

    def __init__(self, *, retry: bool):
        super().__init__()
        self.retry = retry


@final
class Budget:
    """Decides and logs one row at a time, so the log has the decisions in order."""

    def __init__(self, limit: int):
        self._limit = limit
        self._spent = 0
        self._requests = 0
        self._unpriced = False
        self._stored: dict[str, int] = {}
        self._open: dict[int, tuple[RequestRow, int | None]] = {}
        """Admitted requests without a recorded reply, with the most each can cost."""
        self.stopping = False
        self._lock = Lock()
        self._broken = False

    def earlier_tokens(self, request: RequestBody):
        """Tokens of the stored conversation the request continues. None when the proxy did not see it."""
        if request.previous_response_id is None:
            return 0
        return self._stored.get(request.previous_response_id)

    @contextmanager
    def _turn(self):
        """New requests wait only briefly for the log. Replies already in flight wait until it is free."""
        if not self._lock.acquire(timeout=LOG_WAIT_SECONDS):
            raise LogUnavailable(retry=True)
        try:
            if self._broken:
                raise LogUnavailable(retry=False)
            yield
        finally:
            self._lock.release()

    def _write(self, row: Row):
        try:
            if not self._broken:
                log(row)
        except OSError, ValueError:
            self._broken = True
        if self._broken:
            raise LogUnavailable(retry=False)

    def refuse(self, path: ProxyPath, refusal: Refusal):
        with self._turn():
            row = self._refusal(path, refusal.model, refusal.status, refusal.message)
            self._write(row)
        return row

    def admit(self, key: ModelKey, request: RequestBody, highest: int | None):
        with self._turn():
            row = self._decide(key, request, highest)
            if isinstance(row, RequestRow):
                self._open[row.id] = row, highest
            self._write(row)
        return row

    def settle(self, request: RequestRow, reply: Reply):
        with self._lock:
            if self._open.pop(request.id, None) is None:
                # Shutdown already recorded this request as lost.
                return
            match reply:
                case Success(usage=usage, charge=charge):
                    self._spent += charge
                    if isinstance(reply.body.id, str):
                        self._stored[reply.body.id] = usage.inputs + usage.outputs
                case Lost(charge=charge):
                    self._spent += charge
                    usage = None
                case Rejection() | NotSent():
                    usage, charge = None, 0
                case UnknownCharge():
                    self._unpriced = True
                    usage, charge = None, None
            row = ResponseRow(
                time=datetime.now(UTC), event=LogEvent.RESPONSE, id=request.id, key=request.key,
                status=reply.status, usage=usage, cost=charge, lost=isinstance(reply, Lost),
                spent=self._spent, response=reply.body,
            )  # fmt: skip
            self._write(row)

    def abandon(self):
        """Record every open request as lost, so a run that ends during a model call keeps its cost."""
        with self._lock:
            waiting = tuple(self._open.values())
        body = error_body("no reply before the run ended")
        for request, highest in waiting:
            self.settle(request, UnknownCharge(body) if highest is None else Lost(body, highest))

    def _refusal(
        self,
        path: ProxyPath,
        model: JsonValue,
        status: int,
        message: str,
        code: RefusalCode = RefusalCode.PROXY,
    ):
        return RefusedRow(
            time=datetime.now(UTC), event=LogEvent.REFUSED, path=path, model=model,
            status=status, code=code, refused=message, spent=self._spent,
        )  # fmt: skip

    def _fits(self, highest: int | None):
        """Whether a call can run beside the open ones. A call alone may pass the limit, so the total does so
        by at most one call."""
        if not self._open:
            return True
        total = self._spent
        for cost in (highest, *(cost for _, cost in self._open.values())):
            if cost is None:
                return False
            total += cost
        return total <= self._limit

    def _decide(self, key: ModelKey, request: RequestBody, highest: int | None):
        if self.stopping:
            return self._refusal(key.path, key.model, 503, "the proxy is stopping")
        if self._unpriced:
            return self._refusal(key.path, key.model, 502, "the cost of an earlier reply is unknown")
        if self._spent >= self._limit:
            return self._refusal(key.path, key.model, 429, "the run's budget is spent", RefusalCode.BUDGET)
        if not self._fits(highest):
            message = "open calls could use up the rest of the run's budget, so try again when one has ended"
            return self._refusal(key.path, key.model, 429, message, RefusalCode.RESERVED)
        self._requests += 1
        return RequestRow(
            time=datetime.now(UTC), event=LogEvent.REQUEST, id=self._requests, key=key, request=request
        )
