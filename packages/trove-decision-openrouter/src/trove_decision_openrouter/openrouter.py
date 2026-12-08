import math
from dataclasses import dataclass, field
from typing import Literal

from trove_decisions import DecisionModelInput, DecisionModelResult
from trove_provider_openrouter import OpenRouterClient, OpenRouterError

Mode = Literal["decisions", "responses"]


class DecisionProviderError(OpenRouterError):
    """A provider request or response that cannot produce a safe decision."""


@dataclass(frozen=True)
class OpenRouterCompleter:
    """Call OpenRouter Decisions or an OpenAI-compatible Responses endpoint."""

    model: str
    api_key: str = field(repr=False)
    mode: Mode = "decisions"
    api_base: str = "https://openrouter.ai/api/alpha"
    provider: str = "openrouter"
    timeout: float = 30.0
    threshold: float = 0.5
    _client: OpenRouterClient = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("model must be a non-empty string")
        if self.mode not in {"decisions", "responses"}:
            raise ValueError("mode must be 'decisions' or 'responses'")
        client = OpenRouterClient(self.api_key, self.api_base, self.timeout)
        object.__setattr__(self, "_client", client)
        if (
            isinstance(self.threshold, bool)
            or not isinstance(self.threshold, int | float)
            or not math.isfinite(self.threshold)
            or not 0 <= self.threshold <= 1
        ):
            raise ValueError("threshold must be a finite number between 0 and 1")
        if (
            not isinstance(self.provider, str)
            or not self.provider
            or len(self.provider) > 64
        ):
            raise ValueError(
                "provider must be a non-empty string at most 64 characters"
            )

    def __call__(self, request: DecisionModelInput) -> DecisionModelResult:
        try:
            if self.mode == "decisions":
                from .decisions import complete_decisions

                return complete_decisions(self, request)
            from .responses import complete_responses

            return complete_responses(self, request)
        except DecisionProviderError:
            raise
        except OpenRouterError as error:
            raise DecisionProviderError(str(error)) from error

    def _post(self, value: object) -> dict:
        return self._client.post(self.mode, value)


def _result(
    provider: str,
    model: str,
    output,
    *,
    cost: float | None,
    diagnostics: list[str],
):
    return DecisionModelResult(
        provider=provider,
        model=model,
        output=output,
        cost=cost,
        diagnostics=diagnostics,
    )
