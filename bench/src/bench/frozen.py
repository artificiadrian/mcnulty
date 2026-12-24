from collections.abc import Mapping


def frozen[K, V](values: Mapping[K, V]) -> frozendict[K, V]:
    # The type stub declares an `__init__` that takes no values.
    return frozendict(values)  # pyright: ignore[reportCallIssue]
