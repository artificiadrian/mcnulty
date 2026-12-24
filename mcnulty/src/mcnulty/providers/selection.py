"""What a run uses: a provider, one of its models and a reasoning effort."""

from collections.abc import Iterable
from dataclasses import dataclass, replace

from mcnulty.providers.base import Effort, Model, Provider


@dataclass(frozen=True, slots=True)
class Selection:
    provider: Provider
    model: Model
    effort: Effort

    def __post_init__(self):
        if self.effort not in self.model.efforts:
            message = f"{self.id} accepts effort {', '.join(self.model.efforts)}"
            raise ValueError(message)

    @property
    def id(self):
        """`<provider>/<model>`, as given on the command line. The model part may contain slashes."""
        return f"{self.provider.name}/{self.model.name}"


def default_selections(providers: Iterable[Provider]):
    """Every model at its own default effort."""
    return tuple(
        Selection(provider, model, model.default_effort)
        for provider in providers
        for model in provider.models
    )


def select(choices: Iterable[Selection], model_id: str, effort: Effort | None = None):
    """Without an effort the model keeps its default. Raises ValueError for an unknown id or an effort the
    model does not accept."""
    by_id = {choice.id: choice for choice in choices}
    if model_id not in by_id:
        message = f"unknown model {model_id!r}, expected one of {', '.join(by_id)}"
        raise ValueError(message)
    choice = by_id[model_id]
    return replace(choice, effort=effort) if effort else choice
