"""The limits of a run."""

from pydantic import BaseModel, PositiveFloat, PositiveInt


class Limits(BaseModel, frozen=True, strict=True, extra="forbid"):
    turns: PositiveInt = 200
    minutes: PositiveInt | None = None
    """Checked between turns. It also ends a model request and cuts each call's timeout to the time left."""
    usd: PositiveFloat | None = None
    """Model spending at standard prices, checked between turns."""
