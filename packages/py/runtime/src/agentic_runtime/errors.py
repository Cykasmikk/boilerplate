"""Runtime specific errors. All derive from :class:`agentic_core.errors.AppError`."""

from __future__ import annotations

from agentic_core.errors import AppError


class ProviderError(AppError):
    """A model provider call failed. ``retryable`` drives retries and fallbacks."""

    status_code = 502
    code = "provider_error"
    title = "Model provider error"

    def __init__(
        self,
        detail: str,
        *,
        provider: str,
        retryable: bool = False,
        retry_after: float | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(detail, provider=provider, upstream_status=status)
        self.provider = provider
        self.retryable = retryable
        self.retry_after = retry_after
        self.status = status


class ModelRefusalError(AppError):
    status_code = 422
    code = "model_refusal"
    title = "The model declined the request"


class BudgetExceededError(AppError):
    status_code = 422
    code = "budget_exceeded"
    title = "Run budget exceeded"


class MaxStepsExceededError(BudgetExceededError):
    code = "max_steps_exceeded"
    title = "Run exceeded its step limit"


class RunCancelledError(AppError):
    status_code = 409
    code = "run_cancelled"
    title = "Run was cancelled"


class GuardrailViolationError(AppError):
    status_code = 422
    code = "guardrail_violation"
    title = "Content blocked by a guardrail"


class InvalidOutputError(AppError):
    status_code = 502
    code = "invalid_output"
    title = "The model did not produce valid structured output"


class ToolError(AppError):
    """Raised by tools for expected failures; the message is shown to the model."""

    status_code = 422
    code = "tool_error"
    title = "Tool failed"
