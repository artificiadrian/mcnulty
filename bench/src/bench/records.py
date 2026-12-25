"""The base of Bench's validated records."""

from collections.abc import Mapping
from typing import ClassVar

from pydantic import BaseModel, ConfigDict


class Record(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)


def frozen[K, V](values: Mapping[K, V]) -> frozendict[K, V]:
    # The type stub declares an `__init__` that takes no values.
    return frozendict(values)  # pyright: ignore[reportCallIssue]
