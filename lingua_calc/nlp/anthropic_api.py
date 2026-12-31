"""Claude through Anthropic's own API (``LINGUA_PROVIDER=anthropic``).

This exists so a model that Bedrock retires or gates for the account can be
swapped for the same family served directly, by changing ``.env`` rather than
code. The prompt, chunking and JSON recovery are shared with the Bedrock path
(``claude.py``); only the request below differs, and the differences are
deliberate:

- **No ``temperature``.** The SDK speaks API version ``2026-10-21``, which
  rejects sampling parameters on every model. Claude 4.7 and later accept only
  the default anyway, so nothing is lost there; on Sonnet 4.6 this path samples
  at the default where Bedrock sends 0.1.
- **``effort`` instead.** Newer Claude models think before answering by
  default, and that thinking shares the ``MAX_OUTPUT_TOKENS`` budget with the
  JSON. ``LINGUA_ANTHROPIC_EFFORT`` defaults to ``medium``: ``low`` was cheaper
  but let Sonnet 5.5 stop early and skip text (see config.py).
- **Refusal fallback.** ``fallbacks="default"`` asks the API to retry a
  policy-declined request on the model's designated substitute inside the same
  call. On models without one the request simply runs alone.
"""

from __future__ import annotations

import logging

import anthropic

from lingua_calc.config import Settings, is_unset
from lingua_calc.nlp.claude import SYSTEM_PROMPT, ChunkedClaudeProvider

logger = logging.getLogger(__name__)

_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Twice the Bedrock cap: on this path the model's thinking shares the output
# budget with the JSON, and max_chunk_chars was sized for ~11k tokens of JSON
# alone. Safe without streaming because the client sets its own timeout, which
# is what switches off the SDK's non-streaming size check; 32k tokens finish
# well inside bedrock_timeout_seconds.
MAX_OUTPUT_TOKENS = 32000

_CREDENTIALS_HELP = (
    "set ANTHROPIC_API_KEY in .env (create a key at platform.claude.com), "
    "or sign in on this computer with `ant auth login`"
)


class AnthropicClaudeProvider(ChunkedClaudeProvider):
    def __init__(self, settings: Settings | None = None, client: anthropic.Anthropic | None = None) -> None:
        super().__init__(settings)
        if client is None:
            kwargs: dict = {
                "base_url": self._settings.anthropic_base_url,
                "timeout": float(self._settings.bedrock_timeout_seconds),
                # Chunks run in parallel, so rate limits are expected under load;
                # the SDK backs off between attempts.
                "max_retries": 5,
            }
            # pydantic-settings reads .env into Settings, not into os.environ, so
            # a key that lives only in .env has to be handed over explicitly.
            # Without one the SDK resolves credentials itself: ANTHROPIC_API_KEY
            # in the environment, or an `ant auth login` profile.
            if not is_unset(self._settings.anthropic_api_key):
                kwargs["api_key"] = self._settings.anthropic_api_key
            client = anthropic.Anthropic(**kwargs)
        self._client = client

    def _invoke(self, user_message: str) -> tuple[str, str | None]:
        model = self._settings.anthropic_model
        params: dict = {
            "model": model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_message}],
            "betas": [_FALLBACK_BETA],
            "fallbacks": "default",
        }
        if self._settings.anthropic_effort:
            params["output_config"] = {"effort": self._settings.anthropic_effort}

        try:
            response = self._client.beta.messages.create(**params)
        except TypeError as e:
            # The SDK raises a bare TypeError when it finds no credentials at all.
            if "authentication" in str(e).lower():
                raise RuntimeError(f"No Claude API credentials found: {_CREDENTIALS_HELP}.") from e
            raise
        except anthropic.AuthenticationError as e:
            raise RuntimeError(f"The Claude API rejected the credentials: {_CREDENTIALS_HELP}.") from e
        except anthropic.NotFoundError as e:
            raise RuntimeError(
                f"The Claude API does not recognise the model {model!r}. "
                "Check LINGUA_ANTHROPIC_MODEL in .env."
            ) from e

        # Thinking arrives as separate blocks; only text blocks carry the JSON.
        model_text = "".join(block.text for block in response.content if block.type == "text")
        stop_reason = response.stop_reason

        # A refusal fallback answers with a different model. Record what
        # actually served the chunk, so the stored run says so too.
        self._note_model(response.model)
        if response.model != model:
            logger.warning("Chunk answered by fallback model %s instead of %s.", response.model, model)

        self._log_call({
            "provider": "anthropic",
            "model_id": response.model,
            "request_id": response._request_id,
            "input_len": len(user_message),
            "payload": response.to_dict(),
            "model_text": model_text,
            "stop_reason": stop_reason,
        })

        if stop_reason == "refusal":
            details = response.stop_details
            category = getattr(details, "category", None) if details else None
            raise RuntimeError(
                f"Claude declined to analyse a chunk (category: {category or 'unspecified'}; "
                f"request {response._request_id})."
            )
        return model_text, stop_reason
