"""Layered, typed configuration: defaults < .env < environment variables.

Every key is documented in ``.env.example``. Nothing else in the codebase reads
``os.environ`` directly; code receives a :class:`Settings` instance instead.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

LogicalModel = Literal["default", "fast", "reasoning", "embedding"]
PROVIDER_NAMES: tuple[str, ...] = (
    "anthropic",
    "anthropic_bedrock",
    "anthropic_vertex",
    "anthropic_foundry",
    "openai",
    "azure_openai",
    "bedrock",
    "fake",
)
FAKE_CHAT_REF = "fake:fake-chat"
FAKE_EMBEDDING_REF = "fake:fake-embedding"
_INSECURE_SECRET = "dev-only-change-me"  # noqa: S105 - sentinel, rejected outside dev/test

CsvList = Annotated[list[str], NoDecode]


class ModelRef(BaseModel):
    """A concrete ``provider:model`` pair resolved from a logical model name."""

    provider: str
    model: str

    @classmethod
    def parse(cls, raw: str) -> ModelRef:
        provider, sep, model = raw.strip().partition(":")
        if not sep or not model or provider not in PROVIDER_NAMES:
            raise ValueError(
                f"invalid model reference {raw!r}; expected '<provider>:<model id>' "
                f"with provider in {PROVIDER_NAMES}"
            )
        return cls(provider=provider, model=model)

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"


class ModelPrice(BaseModel):
    """USD per million tokens."""

    input: float = 0.0
    output: float = 0.0


class McpServerConfig(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    transport: Literal["stdio", "http"]
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    requires_approval: bool = True
    #: Only these remote tools are registered. None registers every tool listed.
    tools: list[str] | None = None
    #: Expected fingerprint of the registered tool definitions (names, descriptions,
    #: schemas). The server is refused when it differs, so a server cannot change
    #: what its tools say or do after review ("rug pull"). Logged on every connect.
    tools_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _check_transport(self) -> Self:
        if self.transport == "stdio" and not self.command:
            raise ValueError(f"MCP server {self.name!r}: stdio transport needs 'command'")
        if self.transport == "http" and not self.url:
            raise ValueError(f"MCP server {self.name!r}: http transport needs 'url'")
        return self


#: Nominal prices for the fake models so cost tracking is visible in demos.
FAKE_PRICING: dict[str, ModelPrice] = {
    "fake-chat": ModelPrice(input=1.0, output=2.0),
    "fake-embedding": ModelPrice(input=0.1, output=0.0),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ------------------------------------------------------------------ core
    environment: Literal["dev", "test", "staging", "prod"] = "dev"
    app_name: str = "agentic"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["auto", "json", "pretty"] = "auto"
    public_base_url: str = "http://localhost:5173"

    # ------------------------------------------------------------------ data
    database_url: str = Field(min_length=1)
    database_pool_size: int = Field(default=10, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    database_rls_enabled: bool = False
    redis_url: str = Field(min_length=1)

    # ------------------------------------------------------------------ http
    cors_allowed_origins: CsvList = Field(default_factory=list)
    trusted_hosts: CsvList = Field(default_factory=lambda: ["*"])
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024)
    max_upload_bytes: int = Field(default=20_971_520, ge=1024)

    # ------------------------------------------------------------------ auth
    auth_mode: Literal["dev", "oidc"] = "dev"
    auth_dev_private_key: SecretStr = SecretStr("")
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_audience: str = ""
    oidc_scopes: str = "openid profile email"
    oidc_tenant_claim: str = ""
    oidc_roles_claim: str = ""
    auth_default_tenant: str = "demo"
    auth_default_role: str = "member"
    auth_admin_emails: CsvList = Field(default_factory=list)
    session_ttl_seconds: int = Field(default=28_800, ge=60)
    session_absolute_ttl_seconds: int = Field(default=604_800, ge=60)
    secret_key: SecretStr = SecretStr(_INSECURE_SECRET)

    # --------------------------------------------------------- rate limiting
    rate_limit_enabled: bool = True
    rate_limit_user_per_minute: int = Field(default=240, ge=1)
    rate_limit_tenant_per_minute: int = Field(default=2400, ge=1)
    rate_limit_runs_per_minute: int = Field(default=30, ge=1)

    # ------------------------------------------------------------------- llm
    llm_model_default: str = ""
    llm_model_fast: str = ""
    llm_model_reasoning: str = ""
    llm_model_embedding: str = ""
    embedding_dimensions: int = Field(default=1024, ge=8, le=2000)
    llm_pricing: dict[str, ModelPrice] = Field(default_factory=dict)
    llm_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_max_retries: int = Field(default=3, ge=0, le=10)
    llm_max_output_tokens: int = Field(default=16_000, ge=1)

    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_effort: Literal["", "low", "medium", "high", "xhigh", "max"] = ""
    anthropic_vertex_project_id: str = ""
    anthropic_vertex_region: str = "global"
    anthropic_foundry_resource: str = ""
    anthropic_foundry_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    openai_base_url: str = "https://api.openai.com/v1"
    openai_compat_mode: bool = False
    azure_openai_api_key: SecretStr = SecretStr("")
    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = "2024-10-21"
    bedrock_region: str = ""

    # --------------------------------------------------------- agent runtime
    run_max_steps: int = Field(default=16, ge=1)
    run_max_tokens: int = Field(default=200_000, ge=1)
    run_max_cost_usd: float = Field(default=2.0, gt=0)
    run_default_mode: Literal["inline", "queued"] = "inline"
    run_heartbeat_seconds: float = Field(default=5.0, gt=0)
    run_stale_after_seconds: float = Field(default=45.0, gt=0)
    run_event_ttl_seconds: int = Field(default=86_400, ge=60)
    tool_timeout_seconds: float = Field(default=30.0, gt=0)
    http_tool_egress_allowlist: CsvList = Field(default_factory=list)
    mcp_servers: list[McpServerConfig] = Field(default_factory=list)

    # ------------------------------------------------------------ guardrails
    guardrail_pii_redaction: bool = True
    guardrail_injection_mode: Literal["off", "flag", "block"] = "flag"

    # ------------------------------------------------------------- telemetry
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_headers: str = ""
    otel_capture_content: bool = False

    # ------------------------------------------------------------ validators
    @field_validator(
        "cors_allowed_origins",
        "trusted_hosts",
        "auth_admin_emails",
        "http_tool_egress_allowlist",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator(
        "llm_model_default", "llm_model_fast", "llm_model_reasoning", "llm_model_embedding"
    )
    @classmethod
    def _validate_model_chain(cls, value: str) -> str:
        for raw in filter(None, (part.strip() for part in value.split(","))):
            ModelRef.parse(raw)
        return value

    @model_validator(mode="after")
    def _fail_fast(self) -> Self:
        if self.auth_mode == "oidc" and not (self.oidc_issuer and self.oidc_client_id):
            raise ValueError("AUTH_MODE=oidc requires OIDC_ISSUER and OIDC_CLIENT_ID")
        if self.is_production:
            problems: list[str] = []
            if self.secret_key.get_secret_value() in ("", _INSECURE_SECRET):
                problems.append("SECRET_KEY must be set to a strong random value")
            elif len(self.secret_key.get_secret_value()) < 32:
                problems.append("SECRET_KEY must be at least 32 characters")
            if self.auth_mode != "oidc":
                problems.append("AUTH_MODE must be 'oidc' (the dev issuer is disabled)")
            if not self.public_base_url.startswith("https://"):
                problems.append("PUBLIC_BASE_URL must be https")
            if unpriced := self.unpriced_models():
                problems.append(
                    "LLM_PRICING needs an entry for every configured model, or "
                    f"RUN_MAX_COST_USD is not enforced: {', '.join(unpriced)}"
                )
            if problems:
                raise ValueError(
                    f"unsafe configuration for ENVIRONMENT={self.environment}: "
                    + "; ".join(problems)
                )
        return self

    # --------------------------------------------------------------- helpers
    @property
    def is_production(self) -> bool:
        return self.environment in ("staging", "prod")

    @property
    def cookies_secure(self) -> bool:
        return self.public_base_url.startswith("https://")

    def model_chain(self, logical: LogicalModel) -> list[ModelRef]:
        """Resolve a logical name to its fallback chain. Empty config means FakeProvider."""
        raw: str = getattr(self, f"llm_model_{logical}")
        refs = [ModelRef.parse(part) for part in raw.split(",") if part.strip()]
        if refs:
            return refs
        if logical == "embedding":
            return [ModelRef.parse(FAKE_EMBEDDING_REF)]
        if logical != "default" and self.llm_model_default.strip():
            return self.model_chain("default")
        return [ModelRef.parse(FAKE_CHAT_REF)]

    def price_for(self, model: str) -> ModelPrice:
        """Price of ``model``. Providers often answer with a dated snapshot id
        (``gpt-5.4-mini-2026-03-17`` for ``gpt-5.4-mini``), so a configured id
        also prices its ``<id>-<suffix>`` snapshots; the longest match wins."""
        price = self.llm_pricing.get(model) or FAKE_PRICING.get(model)
        if price is not None:
            return price
        prefixes = [key for key in self.llm_pricing if model.startswith(f"{key}-")]
        return self.llm_pricing[max(prefixes, key=len)] if prefixes else ModelPrice()

    def unpriced_models(self) -> list[str]:
        """Configured real models with no ``LLM_PRICING`` entry: their runs cost $0,
        so ``RUN_MAX_COST_USD`` can never stop them."""
        refs = {
            (ref.provider, ref.model)
            for logical in ("default", "fast", "reasoning")
            for ref in self.model_chain(logical)
            if ref.provider != "fake"
        }
        return sorted(
            f"{provider}:{model}" for provider, model in refs if model not in self.llm_pricing
        )

    def otlp_headers(self) -> dict[str, str]:
        pairs = (item.partition("=") for item in self.otel_exporter_otlp_headers.split(",") if item)
        return {key.strip(): value.strip() for key, _, value in pairs if key.strip()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process wide settings. Raises ``pydantic.ValidationError`` on bad or missing config."""
    return Settings()
