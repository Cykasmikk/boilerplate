"""Config driven model registry.

Business logic asks for a *logical* model (``default``, ``fast``, ``reasoning``,
``embedding``). The registry resolves that to a fallback chain of concrete
providers and model ids from settings, so no model id ever appears in code and
switching vendors is an environment change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from agentic_core.errors import ConfigurationError
from agentic_core.settings import LogicalModel, ModelRef, Settings
from agentic_runtime.llm.base import LLMProvider
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.route import ModelRoute, ModelTarget, RetryPolicy
from agentic_runtime.llm.types import Usage

LOGICAL_MODELS: tuple[LogicalModel, ...] = ("default", "fast", "reasoning", "embedding")
ProviderFactory = Callable[[Settings], LLMProvider]


def _anthropic(settings: Settings) -> LLMProvider:
    from anthropic import AsyncAnthropic

    from agentic_runtime.llm.anthropic import AnthropicProvider

    key = settings.anthropic_api_key.get_secret_value()
    if not key:
        raise ConfigurationError("provider 'anthropic' needs ANTHROPIC_API_KEY")
    client = AsyncAnthropic(
        api_key=key,
        base_url=settings.anthropic_base_url,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    )
    return AnthropicProvider(client, name="anthropic", effort=settings.anthropic_effort)


def _anthropic_bedrock(settings: Settings) -> LLMProvider:
    from anthropic import AsyncAnthropicBedrockMantle

    from agentic_runtime.llm.anthropic import AnthropicProvider

    if not settings.bedrock_region:
        raise ConfigurationError("provider 'anthropic_bedrock' needs BEDROCK_REGION")
    client = AsyncAnthropicBedrockMantle(
        aws_region=settings.bedrock_region, timeout=settings.llm_timeout_seconds, max_retries=0
    )
    return AnthropicProvider(client, name="anthropic_bedrock", effort=settings.anthropic_effort)


def _anthropic_vertex(settings: Settings) -> LLMProvider:
    from anthropic import AsyncAnthropicVertex

    from agentic_runtime.llm.anthropic import AnthropicProvider

    if not settings.anthropic_vertex_project_id:
        raise ConfigurationError("provider 'anthropic_vertex' needs ANTHROPIC_VERTEX_PROJECT_ID")
    client = AsyncAnthropicVertex(
        project_id=settings.anthropic_vertex_project_id,
        region=settings.anthropic_vertex_region,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    )
    return AnthropicProvider(client, name="anthropic_vertex", effort=settings.anthropic_effort)


def _anthropic_foundry(settings: Settings) -> LLMProvider:
    from anthropic import AsyncAnthropicFoundry

    from agentic_runtime.llm.anthropic import AnthropicProvider

    key = settings.anthropic_foundry_api_key.get_secret_value()
    if not (settings.anthropic_foundry_resource and key):
        raise ConfigurationError(
            "provider 'anthropic_foundry' needs ANTHROPIC_FOUNDRY_RESOURCE and "
            "ANTHROPIC_FOUNDRY_API_KEY"
        )
    client = AsyncAnthropicFoundry(
        resource=settings.anthropic_foundry_resource,
        api_key=key,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    )
    return AnthropicProvider(client, name="anthropic_foundry", effort=settings.anthropic_effort)


def _openai(settings: Settings) -> LLMProvider:
    from agentic_runtime.llm.openai import OpenAIProvider

    default_url = Settings.model_fields["openai_base_url"].default
    key = settings.openai_api_key.get_secret_value()
    if not key and settings.openai_base_url == default_url:
        raise ConfigurationError(
            "provider 'openai' needs OPENAI_API_KEY (or OPENAI_BASE_URL for a self hosted server)"
        )
    return OpenAIProvider(
        api_key=key,
        base_url=settings.openai_base_url,
        timeout=settings.llm_timeout_seconds,
        compat_mode=settings.openai_compat_mode,
    )


def _azure_openai(settings: Settings) -> LLMProvider:
    from agentic_runtime.llm.openai import AzureOpenAIProvider

    key = settings.azure_openai_api_key.get_secret_value()
    if not (key and settings.azure_openai_endpoint):
        raise ConfigurationError(
            "provider 'azure_openai' needs AZURE_OPENAI_API_KEY and AZURE_OPENAI_ENDPOINT"
        )
    return AzureOpenAIProvider(
        api_key=key,
        endpoint=settings.azure_openai_endpoint,
        api_version=settings.azure_openai_api_version,
        timeout=settings.llm_timeout_seconds,
    )


def _bedrock(settings: Settings) -> LLMProvider:
    from agentic_runtime.llm.bedrock import BedrockProvider

    return BedrockProvider.from_region(
        settings.bedrock_region, timeout=settings.llm_timeout_seconds
    )


def _fake(settings: Settings) -> LLMProvider:
    # A small delay makes token streaming visible in local development.
    return FakeProvider(stream_delay=0.01 if settings.environment == "dev" else 0.0)


PROVIDER_FACTORIES: dict[str, ProviderFactory] = {
    "anthropic": _anthropic,
    "anthropic_bedrock": _anthropic_bedrock,
    "anthropic_vertex": _anthropic_vertex,
    "anthropic_foundry": _anthropic_foundry,
    "openai": _openai,
    "azure_openai": _azure_openai,
    "bedrock": _bedrock,
    "fake": _fake,
}


class ModelRegistry:
    def __init__(
        self,
        settings: Settings,
        *,
        providers: Mapping[str, LLMProvider] | None = None,
        factories: Mapping[str, ProviderFactory] | None = None,
    ) -> None:
        self._settings = settings
        self._providers: dict[str, LLMProvider] = dict(providers or {})
        self._factories = dict(factories or PROVIDER_FACTORIES)
        self._routes: dict[str, ModelRoute] = {}

    def provider(self, name: str) -> LLMProvider:
        if name not in self._providers:
            factory = self._factories.get(name)
            if factory is None:
                raise ConfigurationError(f"unknown model provider {name!r}")
            self._providers[name] = factory(self._settings)
        return self._providers[name]

    def refs(self, logical: LogicalModel) -> list[ModelRef]:
        return self._settings.model_chain(logical)

    def route(self, logical: LogicalModel) -> ModelRoute:
        if logical not in self._routes:
            targets = [
                ModelTarget(provider=self.provider(ref.provider), model=ref.model)
                for ref in self.refs(logical)
            ]
            self._routes[logical] = ModelRoute(
                logical,
                targets,
                retry=RetryPolicy(max_retries=self._settings.llm_max_retries),
                timeout=self._settings.llm_timeout_seconds,
                cost=self.cost,
            )
        return self._routes[logical]

    def cost(self, model: str, usage: Usage) -> float:
        price = self._settings.price_for(model)
        return (usage.input_tokens * price.input + usage.output_tokens * price.output) / 1_000_000

    def validate(self) -> dict[str, list[str]]:
        """Build every route now so bad provider config fails at startup, not mid run."""
        return {
            logical: [str(ref) for ref in self.refs(logical)]
            for logical in LOGICAL_MODELS
            if self.route(logical)
        }

    @property
    def uses_fake(self) -> bool:
        return any(
            ref.provider == "fake" for logical in LOGICAL_MODELS for ref in self.refs(logical)
        )

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()
        self._providers.clear()
        self._routes.clear()
