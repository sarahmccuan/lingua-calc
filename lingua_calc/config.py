from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from ``.env`` or the environment.

    Two rules govern where a value comes from:

    - **App-specific settings are namespaced by ``env_prefix``.** ``db_path``
      reads ``LINGUA_DB_PATH`` and nothing else. The prefix is not decoration:
      ``DB_PATH``, ``PORT``, ``HOST`` and ``MAX_WORKERS`` are names other tools
      set routinely, and an inherited one silently repointing the database or the
      Bedrock concurrency is a failure that looks like a successful run.
    - **Settings owned by someone else keep their standard names.** An explicit
      ``validation_alias`` opts a field out of the prefix, which is how the AWS
      and Bedrock fields below read the variables boto3 users already have set.

    ``populate_by_name`` is deliberately absent. It was here so ``Settings(
    db_path=...)`` worked as a keyword argument — real, and ``tests/conftest.py``
    depends on it — but in ``BaseSettings`` it *also* makes every field name a
    second env var, which is exactly what re-exposed the unprefixed names the
    aliases existed to avoid. Fields without a ``validation_alias`` accept a
    keyword argument by name anyway, so nothing was lost by dropping it.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_prefix="LINGUA_",
    )

    aws_region: str = Field(
        default="us-east-1",
        validation_alias=AliasChoices("AWS_DEFAULT_REGION", "AWS_REGION"),
    )
    # Read from .env (or the environment) and passed explicitly to the Bedrock
    # client. boto3 does NOT read .env on its own, so these fields are what make
    # a pre-filled .env "just work" for a non-technical user. If left unset,
    # boto3's default credential chain (env vars / ~/.aws / IAM role) is used.
    aws_access_key_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("AWS_ACCESS_KEY_ID", "LINGUA_AWS_ACCESS_KEY_ID"),
    )
    aws_secret_access_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("AWS_SECRET_ACCESS_KEY", "LINGUA_AWS_SECRET_ACCESS_KEY"),
    )
    # Which service answers: "bedrock" (Amazon Bedrock, with the AWS
    # credentials above) or "anthropic" (Anthropic's own Claude API). Both send
    # the same prompt and chunking (nlp/claude.py), so switching is an .env
    # change. The direct API is the way out when Bedrock retires a model or will
    # not grant one to the account — both have happened.
    provider: Literal["bedrock", "anthropic"] = "bedrock"
    # Bedrock retires models: Sonnet 4.5 went LEGACY, and an account that has
    # not called a legacy model for 30 days loses access to it outright.
    bedrock_model_id: str = Field(
        default="us.anthropic.claude-sonnet-4-6",
        validation_alias="BEDROCK_MODEL_ID",
    )
    # Standard name, like the AWS fields: the SDK and other tools already use
    # it. Optional even for provider=anthropic — without it the SDK falls back
    # to ANTHROPIC_API_KEY in the environment or an `ant auth login` profile.
    anthropic_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "LINGUA_ANTHROPIC_API_KEY"),
    )
    # Prefixed on purpose (LINGUA_ANTHROPIC_MODEL): a bare ANTHROPIC_MODEL is
    # set by Claude Code and other tools for their own use, and inheriting one
    # would silently change which model parses the text.
    anthropic_model: str = "claude-sonnet-5-5"
    # low | medium | high | xhigh | max, or empty to send none (needed for a
    # model without effort support, such as Haiku 4.5). See nlp/anthropic_api.py.
    # Not "low": on the Plutarch benchmark Sonnet 5.5 at low effort stopped
    # early on 2 of 10 chunks and lost 16% of the text; medium covered 99.6%
    # with the same accuracy (94.6% full parses).
    anthropic_effort: str | None = "medium"
    # Passed to the client explicitly. Left to the SDK, it would follow an
    # inherited ANTHROPIC_BASE_URL — set by gateways and proxies for other
    # tools — and send the key and the text somewhere else.
    anthropic_base_url: str = "https://api.anthropic.com"
    host: str = "127.0.0.1"
    port: int = 8765
    open_browser: bool = True
    # Output is ~7-9 JSON tokens per input char of Greek, so a chunk much larger
    # than this risks the 16000 max_tokens cap, which truncates the call and
    # triggers the (sequential) recursive re-split in BedrockClaudeProvider.
    # 1200 chars (~11k output tokens) leaves comfortable margin under the cap and
    # yields more, smaller chunks that run in parallel.
    max_chunk_chars: int = 1200
    max_workers: int = Field(
        default=8,
        description="Max concurrent Bedrock calls (per chapter fan-out and per chunk fan-out).",
    )
    debug_tracebacks: bool = False
    # Where the token-fact store lives. Persisting each run lets reporting be
    # re-derived without paying for another Bedrock pass, and lets two model runs
    # over the same text be compared. Set LINGUA_PERSIST_RUNS=false to disable.
    db_path: str = "data/lingua_calc.sqlite3"
    persist_runs: bool = True
    # Where the reference vocabulary lists live — a manifest plus one CSV per
    # lexicon. Reference data rather than run data, so it sits beside the store
    # rather than inside it; see lexicon.py for why it is not a table.
    lexicon_dir: str = "data/lexicons"
    # Per-request timeout. Named for Bedrock, where it began; the Claude API
    # client uses the same value.
    bedrock_timeout_seconds: int = Field(
        default=1200,
        validation_alias="BEDROCK_TIMEOUT_SECONDS",
    )

    @property
    def model_id(self) -> str:
        """The model the configured provider will call — what a stored run records."""
        return self.anthropic_model if self.provider == "anthropic" else self.bedrock_model_id


def is_unset(credential: str | None) -> bool:
    """Empty, or still the ``PASTE_…`` placeholder from ``.env.template``.

    A placeholder must be treated as no value at all: sent as a key it would
    override a working ``ant auth login`` sign-in and fail every request.
    """
    return not credential or "PASTE_" in credential


def get_settings() -> Settings:
    return Settings()
