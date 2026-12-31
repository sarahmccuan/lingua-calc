from lingua_calc.config import Settings
from lingua_calc.nlp.base import LemmatizeParseProvider
from lingua_calc.nlp.bedrock import BedrockClaudeProvider

# The Claude API provider (and the `anthropic` package it needs) is imported
# only when asked for. A Bedrock install that pulled this code without running
# `pip install -e .` again then still starts and runs, instead of failing at
# import on a package it never uses.


def make_provider(settings: Settings) -> LemmatizeParseProvider:
    """The provider ``settings.provider`` names (``LINGUA_PROVIDER`` in ``.env``)."""
    if settings.provider == "anthropic":
        return _anthropic_provider_class()(settings)
    return BedrockClaudeProvider(settings)


def _anthropic_provider_class():
    try:
        from lingua_calc.nlp.anthropic_api import AnthropicClaudeProvider
    except ModuleNotFoundError as e:
        if e.name != "anthropic":
            raise
        raise RuntimeError(
            "LINGUA_PROVIDER=anthropic needs the `anthropic` package. "
            "Run `pip install -e .` in the lingua-calc folder, then start the app again."
        ) from e
    return AnthropicClaudeProvider


def __getattr__(name: str):
    if name == "AnthropicClaudeProvider":
        return _anthropic_provider_class()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["AnthropicClaudeProvider", "BedrockClaudeProvider", "LemmatizeParseProvider", "make_provider"]
